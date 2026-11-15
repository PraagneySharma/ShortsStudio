"""Smart moment segmentation: camera cuts are candidate evidence, not boundaries.

Uses local Whisper word timestamps, lexical continuity and sampled visual context.
Optional, explicitly enabled vision-language review only examines uncertain cuts.
Scores are heuristic evidence rankings, never calibrated confidence probabilities.
"""
from __future__ import annotations

from ..models import Boundary
from .boundaries import analyze_video
from .feedback import FeedbackStore
from .media import probe_video, format_time
from .transcript import transcribe_video, speech_context, speech_gap_candidates
from .visual_context import FrameSampler
from .vlm import cloud_configured, judge_boundary


def score_smart_candidate(candidate, speech, visual_shift, feedback=None):
    """Penalize shots within unfinished speech; reward multiple independent cues."""
    cues = candidate.evidence.lower()
    points = 10
    evidence = []
    if "visual change" in cues:
        points += 12
        evidence.append("visual change")
    if "black frame" in cues:
        points += 43
        evidence.append("black frame")
    if "audio pause" in cues:
        points += 15
        evidence.append("audio pause")
    shift = speech.get("topic_shift")
    if shift is not None:
        if shift >= .65:
            points += round(14 + 15*shift)
            evidence.append("topic shift")
        elif shift <= .33:
            points -= 13
            evidence.append("same topic")
    if visual_shift is not None:
        if visual_shift >= .33:
            points += round(12 + 16*visual_shift)
            evidence.append("visual context shift")
            # A sharp, sustained visual change can still indicate a boundary
            # when a video has no intelligible speech.
            if (shift is None and visual_shift >= .45 and
                    "visual change" in cues):
                points += round(10 + 20*visual_shift)
        elif visual_shift <= .12:
            points -= 6
            evidence.append("same visual context")
    if speech.get("crossing"):
        points -= 30
        evidence.append("speech continues")
    elif speech.get("unfinished"):
        points -= 18
        evidence.append("speech continues")
    if speech.get("sentence_end"):
        points += 7
        evidence.append("sentence end")
    if speech.get("speech_gap", 0) >= 1.15 and shift is not None:
        points += 8
        if "audio pause" not in evidence:
            evidence.append("audio pause")

    description = " + ".join(evidence) if evidence else "weak evidence: review"
    if feedback:
        adjustment = feedback.learned_bias(description)
        if adjustment:
            points += adjustment
            description += f" + local feedback {adjustment:+d}"
    return Boundary(candidate.seconds, max(0, min(99, points)), description)


def choose_moments(candidates, duration, minimum=5, target=15, maximum=35,
                   threshold=56):
    """Pick well-supported boundaries; do NOT manufacture timing-based cuts."""
    if not 2 <= minimum < target <= maximum:
        raise ValueError("Expected 2 <= minimum < target <= maximum.")
    eligible = [
        c for c in candidates if c.score >= threshold and
        minimum <= c.seconds <= duration-minimum
    ]
    ranked = sorted(eligible, key=lambda c: (c.score, -c.seconds), reverse=True)
    cuts = []
    for candidate in ranked:
        if any(abs(candidate.seconds-other.seconds) < minimum for other in cuts):
            continue
        cuts.append(candidate)
    # Max is deliberately a soft hint in Smart mode. Never split a joke just to
    # reach an arbitrary video duration.
    return sorted(cuts, key=lambda c: c.seconds)


def _candidate_pool(candidates, words, duration, maximum_candidates=170):
    """Merge shot, silence and dialogue break proposals; cap expensive sampling."""
    generated = list(candidates)
    for second in speech_gap_candidates(words):
        if .4 < second < duration-.4 and not any(
                abs(c.seconds-second) < .7 for c in generated):
            generated.append(Boundary(second, 40, "audio pause"))
    generated.sort(key=lambda c: (-c.score, c.seconds))
    if len(generated) > maximum_candidates:
        # Retain strong cues while also sampling the timeline, rather than
        # processing hundreds of low-value reaction cuts.
        extra = sorted(generated[maximum_candidates:], key=lambda c: c.seconds)
        bucket_count = max(1, maximum_candidates//5)
        sampled = extra[::max(1, len(extra)//bucket_count)][:bucket_count]
        generated = generated[:maximum_candidates-bucket_count]+sampled
    generated.sort(key=lambda c: c.seconds)
    deduped = []
    for proposal in generated:
        if deduped and proposal.seconds-deduped[-1].seconds < .6:
            if proposal.score > deduped[-1].score:
                deduped[-1] = proposal
        else:
            deduped.append(proposal)
    return deduped


def _cloud_review(source, candidates, context_by_second, sampler, duration, report):
    """Review at most 8 ambiguous points at users' explicit request."""
    reviewed = {c.seconds: c for c in candidates}
    uncertain = [c for c in candidates if 33 <= c.score <= 75]
    # Avoid sending many near-identical stills from the same minute.
    selected = []
    for candidate in sorted(uncertain,
                            key=lambda c: abs(c.score-55)):
        if all(abs(candidate.seconds-item.seconds) >= 8 for item in selected):
            selected.append(candidate)
        if len(selected) == 8:
            break
    report(f"Cloud vision checking up to {len(selected)} uncertain cuts...")
    for index, candidate in enumerate(selected, 1):
        second = candidate.seconds
        context = context_by_second.get(second, {})
        left = sampler.jpeg(max(0, second-1.5))
        right = sampler.jpeg(min(duration-.1, second+1.5))
        if not left or not right:
            continue
        try:
            different, confidence, explanation = judge_boundary(
                left, right, context.get("left", ""), context.get("right", ""))
        except RuntimeError as exc:
            report(str(exc))
            continue
        if confidence < .75:
            continue
        adjustment = 26 if different else -31
        updated = max(0, min(99, candidate.score+adjustment))
        label = "AI review: new moment" if different else "AI review: same moment"
        reviewed[second] = Boundary(
            second, updated, candidate.evidence+" + "+label+
            (f" ({explanation})" if explanation else ""))
        report(f"Cloud reviewed {index}/{len(selected)} candidate cuts.")
    return list(reviewed.values())


def analyze_smart(source, minimum=5, target=15, maximum=35, progress=None,
                  *, use_cloud=False, whisper_model="small", cache_root=None):
    """Drop-in alternative to analyze_video returning the same 3-tuple API.

    The detector is intentionally conservative: uncertain candidates are
    displayed for manual review, without inserting guessed cuts every 15 sec.
    """
    if not 2 <= minimum < target <= maximum:
        raise ValueError("Expected 2 <= minimum < target <= maximum.")
    if use_cloud and not cloud_configured():
        raise ValueError("Set OPENROUTER_API_KEY to enable cloud vision review.")
    report = progress or (lambda text: None)
    duration, has_audio = probe_video(source)
    report(f"Smart analysis of {format_time(duration)} (local mode).")
    _, _, raw_candidates = analyze_video(
        source, minimum, target, maximum, report)
    words = []
    if has_audio:
        transcript = transcribe_video(
            source, model=whisper_model, progress=report, cache_root=cache_root)
        words = transcript["words"]
        if not words:
            report("No detectable speech; continuing with visual and audio cues.")
    else:
        report("No audio stream; continuing with visual evidence.")

    pool = _candidate_pool(raw_candidates, words, duration)
    report(f"Comparing context around {len(pool)} potential boundaries...")
    store = FeedbackStore(root=cache_root)
    rescored, contexts = [], {}
    with FrameSampler(source) as sampler:
        for index, candidate in enumerate(pool):
            speech = speech_context(words, candidate.seconds,
                                    window=max(10., min(19., target*.85)))
            contexts[candidate.seconds] = speech
            shift = sampler.visual_shift(candidate.seconds, duration)
            scored = score_smart_candidate(candidate, speech, shift, store)
            rescored.append(scored)
            if (index+1) % 40 == 0:
                report(f"Context checked {index+1}/{len(pool)} candidates...")
        if use_cloud:
            rescored = _cloud_review(
                source, rescored, contexts, sampler, duration, report)

    # Explicit edits on this exact source survive re-analysis. Learning cue
    # weights alone would not reliably remember a particular rejected cut.
    for second, accepted in store.overrides(source).items():
        if second <= minimum or second >= duration-minimum:
            continue
        close = [c for c in rescored if abs(c.seconds-second) < .65]
        rescored = [c for c in rescored if abs(c.seconds-second) >= .65]
        if accepted:
            rescored.append(Boundary(
                second, 99, "previously manually confirmed"))
        elif close:
            rescored.append(Boundary(
                second, 0, "previously rejected: review only"))
    rescored.sort(key=lambda c: c.seconds)
    selected = choose_moments(
        rescored, duration, minimum, target, maximum)
    uncertain = sum(39 <= c.score < 56 for c in rescored)
    report(f"Smart Detection: {len(selected)} likely moments boundaries, "
           f"{uncertain} uncertain cuts to review. No forced timing cuts.")
    return duration, selected, rescored

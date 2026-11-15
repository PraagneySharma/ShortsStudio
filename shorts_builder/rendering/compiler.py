#!/usr/bin/env python3
"""Top 5 video compiler with Shorts formatting, captions and OCR effects.

Retained from the original renderer; standalone Tk interface removed.
"""

import subprocess
import json
from pathlib import Path
import re
import unicodedata
import tempfile
import shutil
from .fonts import ensure_inter_font
from ..config import ROOT

from PIL import Image, ImageDraw, ImageFont

FONT_ROOT = ROOT / "assets" / "fonts"
try:
    import cv2  # for frame sampling
    import numpy as np
    CV2_AVAILABLE = True
except Exception:
    CV2_AVAILABLE = False
try:
    import easyocr  # OCR for caption detection
    EASYOCR_AVAILABLE = True
except Exception:
    EASYOCR_AVAILABLE = False
try:
    from pilmoji import Pilmoji
    PILMOJI_AVAILABLE = True
except Exception:
    PILMOJI_AVAILABLE = False
# AI transcription removed per user request

class SimpleVideoCompiler:
    def __init__(self, progress_callback=None, blur_captions=True, mute_profanity=True, enable_karaoke_captions=True):
        try:
            self.temp_dir = Path(tempfile.mkdtemp())
            print(f"[INFO] Created temporary directory: {self.temp_dir}")
        except Exception as e:
            print(f"[WARNING] Failed to create temp directory: {e}")
            # Fallback to current directory
            self.temp_dir = Path.cwd() / "temp_video_processing"
            self.temp_dir.mkdir(exist_ok=True)
            print(f"[INFO] Using fallback directory: {self.temp_dir}")

        self.progress_callback = progress_callback
        self.blur_captions = blur_captions
        self.mute_profanity = mute_profanity
        self.enable_karaoke_captions = enable_karaoke_captions

        # Video settings for YouTube Shorts (9:16 aspect ratio)
        self.width = 1080
        self.height = 1920
        self.fps = 30
        self.clip_duration = 8  # seconds per clip

        # Profanity filtering configuration
        self.mute_padding_s = 0.0  # 0 ms padding
        # Base roots (normalized lowercase) to be expanded with suffixes
        self._profanity_base_roots = {
            "ass", "fuck", "bitch", "hoe", "slut", "whore", "nigger", "nigga", "shit",
            "boob", "butt", "cock", "coon", "cum", "pussy", "faggot", "retard",
            "meth", "weed", "coke", "penis", "vagina", "tit", "rape", "slave",
            "gay", "sex",
        }
        # Suffixes to add to each root
        self._profanity_suffixes = ("s", "es", "ed", "ing", "ings", "er", "ers")
        # Compounds and irregular/common variants that aren't simple suffixes
        self._profanity_compounds = {
            # Compounds and irregulars
            "bullshit", "shithead", "shitheads", "shitty",
            "motherfucker", "motherfuckers", "motherfucking",
            # Curated compounds for 'ass'
            "asshole", "assholes", "dumbass", "dumbasses", "jackass", "jackasses",
            "badass", "badasses", "asshat", "asshats", "asswipe", "asswipes", "bitchass",
        }
        # Build the full set: roots, root+suffixes, and compounds
        expanded = set()
        for root in self._profanity_base_roots:
            expanded.add(root)
            for suf in self._profanity_suffixes:
                expanded.add(f"{root}{suf}")
        self._profanity_set = expanded | self._profanity_compounds
        self._word_boundary_regex = re.compile(r"^\w+$")

        # OCR reader (lazy init)
        self._ocr_reader = None
        # Cache for caption PNG renders to avoid recomputation
        self._caption_png_cache = {}
        # Sticky caption boxes: detect once on first clip, reuse for rest of video
        self._caption_boxes_sticky = True
        self._sticky_caption_boxes_norm = None  # list[(nx, ny, nw, nh)] normalized to ROI
        self._sticky_roi_size = None  # (fgw, fgh) used for normalization

    def _compute_foreground_rect(self, source_video_path: str):
        probe_cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", source_video_path]
        result = subprocess.run(probe_cmd, capture_output=True, text=True)
        try:
            streams = json.loads(result.stdout)["streams"]
            v = next(s for s in streams if s.get("codec_type") == "video")
            cw = int(v.get("width", self.width))
            ch = int(v.get("height", self.height))
        except Exception:
            cw, ch = self.width, self.height

        W, H = self.width, self.height
        s = min(W / max(1, cw), H / max(1, ch))
        sw = int(round(cw * s))
        sh = int(round(ch * s))
        x = (W - sw) // 2
        y = (H - sh) // 2 + 200  # matches pad y offset used in process_clip
        x = max(0, min(x, W - sw))
        y = max(0, min(y, H - sh))
        return x, y, sw, sh

    def _normalize_boxes_to_roi(self, boxes, roi):
        """Normalize boxes to ROI coordinates (0-1 range).

        Args:
            boxes: list of (x, y, w, h) in full-frame coords
            roi: (fgx, fgy, fgw, fgh) foreground region

        Returns:
            list of (nx, ny, nw, nh) normalized coordinates (0-1)
        """
        fgx, fgy, fgw, fgh = roi
        out = []
        for (x, y, w, h) in boxes:
            nx = (x - fgx) / max(1, fgw)
            ny = (y - fgy) / max(1, fgh)
            nw = w / max(1, fgw)
            nh = h / max(1, fgh)
            out.append((nx, ny, nw, nh))
        return out

    def _denormalize_boxes_from_roi(self, norm_boxes, roi):
        """Convert normalized boxes back to full-frame coordinates.

        Args:
            norm_boxes: list of (nx, ny, nw, nh) normalized coordinates (0-1)
            roi: (fgx, fgy, fgw, fgh) foreground region

        Returns:
            list of (x, y, w, h) in full-frame coords
        """
        fgx, fgy, fgw, fgh = roi
        out = []
        for (nx, ny, nw, nh) in norm_boxes:
            x = int(round(fgx + nx * fgw))
            y = int(round(fgy + ny * fgh))
            w = int(round(nw * fgw))
            h = int(round(nh * fgh))
            out.append((x, y, w, h))
        return out

    def _ensure_ocr_reader(self):
        if not EASYOCR_AVAILABLE:
            return None
        if self._ocr_reader is None:
            try:
                self._ocr_reader = easyocr.Reader(['en'], gpu=False, verbose=False)
            except Exception as e:
                self.safe_print(f"[WARNING] EasyOCR init failed: {e}")
                self._ocr_reader = None
        return self._ocr_reader

    def _detect_caption_boxes(self, video_path: str, sample_fps: float = 2.0, bottom_ratio: float = 0.3, roi: tuple = None):
        """Detect likely caption text boxes in the bottom region using EasyOCR.
        Returns list of (x, y, w, h) in video pixel coordinates.
        """
        if not (CV2_AVAILABLE and EASYOCR_AVAILABLE):
            self.safe_print("[INFO] Caption detection unavailable (cv2/easyocr not installed)")
            return []

        reader = self._ensure_ocr_reader()
        if reader is None:
            return []

        cap = None
        boxes_all = []
        try:
            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                self.safe_print("[WARNING] Could not open video for OCR")
                return []

            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            step = max(1, int(round(fps / sample_fps)))
            # Ensure we sample a minimum amount of time before early exit
            min_seconds_scanned = 4.0

            if roi:
                rx, ry, rw, rh = roi
                rx1 = min(width, rx + rw)
                ry1 = min(height, ry + rh)
                y0 = ry + int(rh * (1.0 - bottom_ratio))
                y0 = max(ry, min(y0, ry1))
                y1 = ry1
                x0 = rx
                x1 = rx1
            else:
                x0 = 0
                x1 = width
                y0 = int(height * (1.0 - bottom_ratio))
                y1 = height

            frame_idx = 0
            sampled = 0
            hits = 0
            while True:
                ret = cap.grab()
                if not ret:
                    break
                if frame_idx % step == 0:
                    ok, frame = cap.retrieve()
                    if not ok:
                        break
                    crop = frame[y0:y1, x0:x1]
                    # Downscale for OCR if large (speeds up EasyOCR)
                    roi_h, roi_w = crop.shape[0], crop.shape[1]
                    scale = 1.0
                    if roi_w > 960:
                        scale = 960.0 / roi_w
                        new_w = int(roi_w * scale)
                        new_h = max(1, int(roi_h * scale))
                        crop_small = cv2.resize(crop, (new_w, new_h), interpolation=cv2.INTER_AREA)
                    else:
                        crop_small = crop
                    # Convert to RGB for OCR
                    roi_rgb = cv2.cvtColor(crop_small, cv2.COLOR_BGR2RGB)
                    try:
                        results = reader.readtext(roi_rgb, detail=1, paragraph=False)
                        # Only count frames where at least one accepted subtitle-like box is detected
                        accepted_this_frame = False
                        for (pts, text, conf) in results:
                            if not text:
                                continue
                            # pts is 4-point polygon in ROI coords; get bbox
                            sx_scale = 1.0 / scale
                            sy_scale = 1.0 / scale
                            xs = [int(p[0] * sx_scale) for p in pts]
                            ys = [int(p[1] * sy_scale) for p in pts]
                            x_min = max(0, int(min(xs)))
                            x_max = min((x1 - x0), int(max(xs)))
                            y_min = max(0, int(min(ys)))
                            y_max = min((y1 - y0), int(max(ys)))
                            w = x_max - x_min
                            h = y_max - y_min
                            # Further relaxed heuristics for better recall
                            if (
                                w >= 200 and h >= 18 and conf >= 0.35 and
                                (w / max(1, h)) >= 1.8
                            ):
                                # Map to full-frame coords
                                boxes_all.append((x0 + x_min, y0 + y_min, w, h))
                                accepted_this_frame = True
                        if accepted_this_frame:
                            hits += 1
                            # Early-exit only after enough accepted frames AND minimum seconds scanned
                            if hits >= 10 and sampled >= int(sample_fps * min_seconds_scanned):
                                break
                    except Exception:
                        # Ignore OCR errors per frame
                        pass
                    sampled += 1
                frame_idx += 1

            # Merge boxes across frames by proximity
            def iou(a, b):
                ax, ay, aw, ah = a
                bx, by, bw, bh = b
                ax2, ay2 = ax + aw, ay + ah
                bx2, by2 = bx + bw, by + bh
                inter_w = max(0, min(ax2, bx2) - max(ax, bx))
                inter_h = max(0, min(ay2, by2) - max(ay, by))
                inter = inter_w * inter_h
                union = aw * ah + bw * bh - inter
                return inter / union if union > 0 else 0.0

            grouped = []
            used = [False] * len(boxes_all)
            for i, bi in enumerate(boxes_all):
                if used[i]:
                    continue
                cluster = [bi]
                used[i] = True
                for j in range(i + 1, len(boxes_all)):
                    if used[j]:
                        continue
                    if iou(bi, boxes_all[j]) >= 0.3:
                        cluster.append(boxes_all[j])
                        used[j] = True
                # Aggregate cluster to mean box
                xs = [b[0] for b in cluster]
                ys = [b[1] for b in cluster]
                ws = [b[2] for b in cluster]
                hs = [b[3] for b in cluster]
                avg = (
                    int(np.mean(xs)),
                    int(np.mean(ys)),
                    int(np.mean(ws)),
                    int(np.mean(hs)),
                )
                # Keep clusters seen >= 2 times
                if len(cluster) >= 2:
                    grouped.append(avg)

            # Expand with margin and clamp
            margin = 14
            final_boxes = []
            for (x, y, w, h) in grouped:
                nx = max(0, x - margin)
                ny = max(0, y - margin)
                nw = min(width - nx, w + 2 * margin)
                nh = min(height - ny, h + 2 * margin)
                final_boxes.append((nx, ny, nw, nh))

            return final_boxes
        except Exception as e:
            self.safe_print(f"[WARNING] Caption detection failed: {e}")
            return []
        finally:
            if cap is not None:
                cap.release()

        # AI transcription is disabled
        self.safe_print("[INFO] AI descriptions disabled - using manual/static descriptions only")

    def update_progress(self, message):
        """Update progress callback if available."""
        if self.progress_callback:
            self.progress_callback(message)

    def safe_print(self, message):
        """Print message with safe encoding for Windows console."""
        try:
            # Try to encode and decode to remove problematic characters
            safe_message = message.encode('ascii', errors='ignore').decode('ascii')
            print(safe_message)
        except Exception:
            # Fallback to very simple safe print
            try:
                print(str(message))
            except Exception:
                print("[INFO]")

    # Transcription-related functions removed/disabled

    # def transcribe_audio(self, audio_path): pass

    # def compress_to_caption(self, text): pass

    def _generate_candidates(self, text):
        """Generate candidate phrases from transcript."""
        import re

        # Extract noun chunks and proper nouns

        candidates = set()
        words = text.split()

        # Generate 1-5 word phrases
        for i in range(len(words)):
            for length in range(1, min(6, len(words) - i + 1)):
                phrase = ' '.join(words[i:i+length])
                # Clean phrase
                phrase = re.sub(r'[^\w\s]', '', phrase).strip()
                if phrase and len(phrase.split()) <= 5:
                    candidates.add(phrase)

        # Extract verb-object pairs (simple heuristic)
        for i in range(len(words) - 1):
            if len(words[i]) > 3 and len(words[i+1]) > 3:  # Simple verb-object detection
                candidates.add(f"{words[i]} {words[i+1]}")

        return list(candidates)

    def _score_candidate(self, candidate, text):
        """Score a candidate phrase using weighted rubric."""

        # Salience (TF-IDF approximation)
        salience = self._calculate_salience(candidate, text)

        # Coverage (overlap with transcript)
        coverage = self._calculate_coverage(candidate, text)

        # Concreteness (contains concrete noun or action verb)
        concreteness = self._calculate_concreteness(candidate)

        # Readability (no mid-phrase stopwords)
        readability = self._calculate_readability(candidate)

        # Length fit (prefer 2-4 words)
        length_fit = self._calculate_length_fit(candidate)

        # Composite score
        score = (0.45 * salience +
                0.25 * coverage +
                0.15 * concreteness +
                0.10 * readability +
                0.05 * length_fit)

        return score

    def _calculate_salience(self, candidate, text):
        """Calculate salience score (TF-IDF approximation)."""
        candidate_words = candidate.split()
        text_words = text.split()

        # Simple term frequency
        tf = sum(1 for word in candidate_words if word in text_words) / len(text_words)

        # Simple inverse document frequency approximation
        idf = 1.0  # Simplified for single document

        return tf * idf

    def _calculate_coverage(self, candidate, text):
        """Calculate coverage score (overlap with transcript)."""
        candidate_words = set(candidate.split())
        text_words = set(text.split())

        if not text_words:
            return 0

        overlap = len(candidate_words.intersection(text_words))
        return overlap / len(text_words)

    def _calculate_concreteness(self, candidate):
        """Calculate concreteness score."""
        concrete_words = {
            'fix', 'make', 'build', 'create', 'repair', 'solve', 'run', 'jump', 'dance', 'sing',
            'car', 'house', 'food', 'money', 'phone', 'computer', 'game', 'book', 'movie',
            'dog', 'cat', 'person', 'man', 'woman', 'child', 'family', 'friend'
        }

        candidate_words = set(candidate.lower().split())
        concrete_count = len(candidate_words.intersection(concrete_words))

        return min(1.0, concrete_count / max(1, len(candidate_words)))

    def _calculate_readability(self, candidate):
        """Calculate readability score."""
        stopwords = {'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for', 'of', 'with', 'by'}
        words = candidate.split()

        # Penalize mid-phrase stopwords
        mid_stopwords = sum(1 for word in words[1:-1] if word in stopwords)
        return max(0, 1 - (mid_stopwords / max(1, len(words))))

    def _calculate_length_fit(self, candidate):
        """Calculate length fit score (prefer 2-4 words)."""
        word_count = len(candidate.split())

        if word_count == 1:
            return 0.5
        elif 2 <= word_count <= 4:
            return 1.0
        elif word_count == 5:
            return 0.8
        else:
            return 0.2

    def _title_case(self, text):
        """Convert text to title case and censor swear words."""
        words = text.split()
        censored_words = []

        for word in words:
            censored_word = self._censor_swear_word(word)
            censored_words.append(censored_word.capitalize())

        return ' '.join(censored_words)

    def _censor_swear_word(self, word):
        """Censor swear words by replacing middle letters with asterisks."""
        # List of common swear words to censor
        swear_words = {
            'fuck', 'shit', 'bitch', 'damn', 'hell', 'ass', 'bastard', 'crap',
            'piss', 'dick', 'cock', 'pussy', 'whore', 'slut', 'faggot', 'nigger',
            'nigga', 'cunt', 'twat', 'wanker', 'bollocks', 'bloody', 'bugger'
        }

        # Clean the word (remove punctuation)
        clean_word = word.lower().strip('.,!?;:"()[]{}')

        # Check if it's a swear word
        if clean_word in swear_words:
            if len(word) <= 2:
                return word  # Don't censor very short words
            elif len(word) == 3:
                return word[0] + '*' + word[2]  # f*k
            elif len(word) == 4:
                return word[0] + '**' + word[3]  # f**k
            else:
                # For longer words, censor middle letters
                first_letter = word[0]
                last_letter = word[-1]
                middle_asterisks = '*' * (len(word) - 2)
                return first_letter + middle_asterisks + last_letter

        return word

    def _fallback_caption(self, text):
        """Fallback caption generation."""
        # Try to find best verb-object pair
        words = text.split()
        for i in range(len(words) - 1):
            if len(words[i]) > 3 and len(words[i+1]) > 3:
                return f"{words[i].capitalize()} {words[i+1].capitalize()}"

        # Try to find proper noun phrase
        proper_nouns = [word for word in words if word[0].isupper()]
        if proper_nouns:
            return proper_nouns[0].capitalize()

        # Heuristic actions
        return "Quick Action"

    def _ensure_fit_width(self, text):
        """Ensure text fits within video width by wrapping to multiple lines if necessary."""
        # Estimate character width (roughly 20-25 pixels per character for 54pt font)
        max_chars_per_line = self.width // 25  # Conservative estimate

        if len(text) <= max_chars_per_line:
            return text

        # Split text into words and wrap to multiple lines
        words = text.split()
        lines = []
        current_line = ""

        for word in words:
            # Check if adding this word would exceed the line limit
            if len(current_line + " " + word) <= max_chars_per_line:
                if current_line:
                    current_line += " " + word
                else:
                    current_line = word
            else:
                # Start a new line
                if current_line:
                    lines.append(current_line)
                current_line = word

        # Add the last line
        if current_line:
            lines.append(current_line)

        # Return the first line (we'll handle multi-line display separately)
        return lines[0] if lines else text

    def find_mp4_files(self):
        """Find all MP4 files in the input folder."""
        mp4_files = list(self.input_folder.glob("*.mp4"))
        if len(mp4_files) < 5:
            raise ValueError(f"Need at least 5 MP4 files, found {len(mp4_files)}")
        return mp4_files

    def create_concat_file(self, video_files):
        """Create a concat file for FFmpeg."""
        concat_file = self.temp_dir / "concat.txt"
        with open(concat_file, 'w') as f:
            for video_file in video_files:
                f.write(f"file '{video_file}'\n")
        return concat_file

    def create_text_overlay_png(self, text: str, font_size: int = 54, text_color: str = "black", bg_color: str = "transparent", font_type: str = "italic", add_border: bool = False, padding_x: int = None, padding_y: int = None):
        """Create a PNG overlay with text using Pillow - improved version with sanitization."""
        # Sanitize input text
        sanitized_text = self.sanitize_text(text)

        if not sanitized_text:
            # Create empty PNG if no text
            img = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
            png_file = self.temp_dir / f"empty_overlay_{hash(str(text))}.png"
            img.save(png_file, "PNG")
            return str(png_file)

        # Create assets directory
        assets_dir = self.temp_dir / "assets"
        assets_dir.mkdir(exist_ok=True)

        # Try to load appropriate Montserrat font based on type
        font_path = None
        try:
            if font_type == "black":
                # Use Montserrat-Black for numbers
                montserrat_font = FONT_ROOT / "static" / "Montserrat-Black.ttf"
                font_name = "Montserrat-Black"
            else:
                # Use Montserrat-BlackItalic for descriptions and titles
                montserrat_font = FONT_ROOT / "static" / "Montserrat-BlackItalic.ttf"
                font_name = "Montserrat-BlackItalic"

            if montserrat_font.exists():
                font_path = str(montserrat_font)
                print(f"[SUCCESS] Using {font_name}: {font_path}")
            else:
                print(f"[WARNING] {font_name} not found, using system default")
                font_path = ensure_inter_font()
        except Exception as e:
            print(f"[WARNING] Font loading error: {e}")
            font_path = ensure_inter_font()

        # Create image with text
        try:
            if font_path and font_path != "arial":
                font = ImageFont.truetype(font_path, font_size)
            else:
                font = ImageFont.load_default()
        except Exception:
            font = ImageFont.load_default()

        # Calculate text size
        bbox = font.getbbox(sanitized_text)
        text_width = bbox[2] - bbox[0]
        text_height = bbox[3] - bbox[1]

        # Create image with padding (allow separate X/Y padding)
        pad_x = 20 if padding_x is None else int(padding_x)
        pad_y = 20 if padding_y is None else int(padding_y)
        img_width = text_width + (pad_x * 2)
        img_height = text_height + (pad_y * 2)

        # Create image
        if bg_color == "transparent":
            img = Image.new("RGBA", (img_width, img_height), (0, 0, 0, 0))
        else:
            img = Image.new("RGBA", (img_width, img_height), bg_color)

        draw = ImageDraw.Draw(img)

        # Draw text
        text_x = pad_x
        text_y = pad_y

        # Parse color
        if text_color == "black":
            color = (0, 0, 0, 255)
        elif text_color == "white":
            color = (255, 255, 255, 255)
        elif text_color == "blue":
            color = (0, 0, 255, 255)
        elif text_color == "yellow":
            color = (255, 255, 0, 255)  # Bright yellow for 1st place
        elif text_color == "silver":
            color = (192, 192, 192, 255)  # Silver for 2nd place
        elif text_color == "bronze":
            color = (205, 127, 50, 255)  # Bronze for 3rd place
        else:
            color = (0, 0, 0, 255)  # Default to black

        if PILMOJI_AVAILABLE:
            # Use Pilmoji to render text with emoji support (including border by offset draws)
            with Pilmoji(img) as pilmoji:
                if add_border:
                    border_color = (0, 0, 0, 255)
                    border_width = 4
                    for dx in range(-border_width, border_width + 1):
                        for dy in range(-border_width, border_width + 1):
                            if dx != 0 or dy != 0:
                                pilmoji.text((text_x + dx, text_y + dy), sanitized_text, font=font, fill=border_color)
                # Main text
                pilmoji.text((text_x, text_y), sanitized_text, font=font, fill=color)
        else:
            # Fallback: standard PIL draw without emoji support
            if add_border:
                border_color = (0, 0, 0, 255)
                border_width = 4
                for dx in range(-border_width, border_width + 1):
                    for dy in range(-border_width, border_width + 1):
                        if dx != 0 or dy != 0:
                            draw.text((text_x + dx, text_y + dy), sanitized_text, font=font, fill=border_color)
            draw.text((text_x, text_y), sanitized_text, font=font, fill=color)

        # Save PNG
        png_file = self.temp_dir / f"text_overlay_{hash(sanitized_text)}.png"
        img.save(png_file, "PNG")

        return str(png_file)

    def overlay_png_ffmpeg(self, input_video: str, output_video: str, png_file: str, x: int, y: int):
        """Overlay PNG on video using FFmpeg."""
        cmd = [
            "ffmpeg", "-y",
            "-i", input_video,
            "-i", png_file,
            "-filter_complex", f"[0:v][1:v]overlay={x}:{y}",
            "-c:a", "copy",
            output_video
        ]
        subprocess.run(cmd, check=True)

    def _apply_caption_box_inpaint(self, input_video: str, boxes: list, radius: int = 6, dilate_px: int = 2, method: str = "telea") -> str:
        """
        Content-aware fill for entire caption boxes using OpenCV inpainting.
        Fills each box from surrounding context (multi-color/pattern continuation).
        method: "telea" (fast, edge-aware) or "ns" (Navier-Stokes).
        """
        if not (CV2_AVAILABLE and boxes):
            return input_video

        cap = cv2.VideoCapture(input_video)
        if not cap.isOpened():
            return input_video

        writer = None
        temp_noaudio = None
        try:
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            vw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            vh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

            temp_noaudio = str(self.temp_dir / f"boxfill_noaudio_{Path(input_video).stem}.mp4")
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            writer = cv2.VideoWriter(temp_noaudio, fourcc, fps, (vw, vh))
            if not writer.isOpened():
                cap.release()
                return input_video

            # Clamp boxes once
            clamped = []
            for (x, y, w, h) in boxes:
                sx = max(0, min(int(x), vw - 1))
                sy = max(0, min(int(y), vh - 1))
                sw = max(2, min(int(w), vw - sx))
                sh = max(2, min(int(h), vh - sy))
                clamped.append((sx, sy, sw, sh))

            # Build mask once
            mask = np.zeros((vh, vw), dtype=np.uint8)
            for (sx, sy, sw, sh) in clamped:
                cv2.rectangle(mask, (sx, sy), (sx + sw, sy + sh), 255, thickness=-1)
            if dilate_px > 0:
                kernel = np.ones((max(1, dilate_px), max(1, dilate_px)), np.uint8)
                mask = cv2.dilate(mask, kernel, iterations=1)

            inpaint_flag = cv2.INPAINT_TELEA if method.lower() != "ns" else cv2.INPAINT_NS

            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                # Content-aware fill with precomputed mask
                filled = cv2.inpaint(frame, mask, float(radius), inpaint_flag)
                writer.write(filled)

        finally:
            cap.release()
            try:
                if writer is not None:
                    writer.release()
            except Exception:
                pass

        if not temp_noaudio:
            return input_video

        # Mux original audio back
        output = str(self.temp_dir / f"boxfill_{Path(input_video).stem}.mp4")
        cmd_mux = [
            "ffmpeg", "-y",
            "-i", temp_noaudio,
            "-i", input_video,
            "-map", "0:v:0",
            "-map", "1:a?",
            "-c:v", "libx264",
            "-c:a", "copy",
            "-preset", "ultrafast",
            output
        ]
        try:
            subprocess.run(cmd_mux, check=True, capture_output=True, text=True)
            return output
        except Exception:
            return temp_noaudio

    def overlay_multiple_pngs_ffmpeg(self, input_video: str, output_video: str, png_overlays: list):
        """Overlay multiple PNGs on video using FFmpeg in a single command."""
        if not png_overlays:
            # No overlays to add, just copy the input
            shutil.copy2(input_video, output_video)
            return

        # Build FFmpeg command with multiple inputs
        cmd = ["ffmpeg", "-y", "-i", input_video]

        # Add PNG inputs
        for png_file, x, y in png_overlays:
            cmd.extend(["-i", png_file])

        # Build filter complex for all overlays in a single chain
        filter_parts = []
        current_input = "[0:v]"

        for i, (png_file, x, y) in enumerate(png_overlays):
            png_input = f"[{i+1}:v]"
            if i == len(png_overlays) - 1:
                # Last overlay, no intermediate label needed
                filter_parts.append(f"{current_input}{png_input}overlay={x}:{y}")
            else:
                # Intermediate overlay, add label for next step
                filter_parts.append(f"{current_input}{png_input}overlay={x}:{y}[overlay{i}]")
                current_input = f"[overlay{i}]"

        filter_complex = ";".join(filter_parts)

        cmd.extend([
            "-filter_complex", filter_complex,
            "-c:a", "copy",
            "-preset", "ultrafast",  # Use fastest encoding preset
            output_video
        ])

        print(f"[INFO] Running single FFmpeg command with {len(png_overlays)} overlays")
        subprocess.run(cmd, check=True)

    def _overlay_timeboxed_pngs_ffmpeg(self, input_video: str, output_video: str, timed_overlays: list):
        """Overlay PNGs with per-overlay time windows using enable=between(t,t0,t1)."""
        if not timed_overlays:
            shutil.copy2(input_video, output_video)
            return
        cmd = ["ffmpeg", "-y", "-i", input_video]
        for ov in timed_overlays:
            cmd.extend(["-i", ov["png"]])
        parts = []
        prev = "[0:v]"
        for i, ov in enumerate(timed_overlays):
            out_label = f"[v{i+1}]"
            expr = f"between(t,{ov['t0']:.3f},{ov['t1']:.3f})"
            parts.append(f"{prev}[{i+1}:v]overlay={ov['x']}:{ov['y']}:enable='{expr}'{out_label}")
            prev = out_label
        filter_complex = ";".join(parts)
        final_label = prev
        cmd.extend([
            "-filter_complex", filter_complex,
            "-map", final_label,
            "-map", "0:a?",
            "-c:v", "libx264",
            "-c:a", "copy",
            "-preset", "ultrafast",
            output_video
        ])
        subprocess.run(cmd, check=True, capture_output=True, text=True)

    def _censor_word_if_profane(self, token: str) -> str:
        norm = self._normalize_token(token)
        if self._is_profane(norm):
            if len(token) <= 2:
                return token
            # Always censor just one letter in the middle
            mid_idx = len(token) // 2
            return token[:mid_idx] + "*" + token[mid_idx+1:]
        return token

    def _transcribe_segments_with_words(self, media_path: str):
        """Return list of segments with per-word timings for karaoke captions."""
        try:
            from faster_whisper import WhisperModel
        except Exception:
            self.safe_print("[WARNING] faster-whisper not installed; skipping captions")
            return None
        try:
            model = WhisperModel("tiny.en", device="cpu", compute_type="int8")
            segments, info = model.transcribe(
                media_path,
                word_timestamps=True,
                language="en",
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 400}
            )
            out = []
            for seg in segments:
                words = []
                if hasattr(seg, 'words') and seg.words:
                    for w in seg.words:
                        if w.word is not None and w.start is not None and w.end is not None:
                            words.append({"text": w.word, "start": float(w.start), "end": float(w.end)})
                if words:
                    text = " ".join(self._censor_word_if_profane(w["text"]) for w in words)
                    out.append({"start": float(seg.start), "end": float(seg.end), "text": text, "words": words})
            return out
        except Exception as e:
            self.safe_print(f"[WARNING] Segment transcription failed: {e}")
            return None

    def _create_caption_overlay_png(self, words_list, highlight_idx: int, font_size: int = 54, pad_x: int = 20, pad_y: int = 14):
        """Create a single-line caption PNG with current word highlighted in green."""
        key = (tuple(words_list), int(highlight_idx), int(font_size), int(pad_x), int(pad_y))
        if hasattr(self, "_caption_png_cache") and key in self._caption_png_cache:
            return self._caption_png_cache[key]
        try:
            montserrat_font = FONT_ROOT / "static" / "Montserrat-BlackItalic.ttf"
            if montserrat_font.exists():
                font = ImageFont.truetype(str(montserrat_font), font_size)
            else:
                font = ImageFont.truetype(ensure_inter_font(), font_size)
        except Exception:
            font = ImageFont.load_default()

        pieces = []
        total_w = pad_x
        max_h = 0
        for i, w in enumerate(words_list):
            bbox = font.getbbox(w)
            w_w = bbox[2] - bbox[0]
            w_h = bbox[3] - bbox[1]
            pieces.append((w, w_w))
            total_w += w_w + (8 if i > 0 else 0)
            max_h = max(max_h, w_h)
        total_w += pad_x
        img_h = max_h + 2 * pad_y
        img_w = max(total_w, 10)

        img = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        x = pad_x
        y = pad_y
        for i, (wtext, w_w) in enumerate(pieces):
            color = (0, 255, 0, 255) if i == highlight_idx else (255, 255, 255, 255)
            border_color = (0, 0, 0, 255)
            bw = 3
            for dx in range(-bw, bw + 1):
                for dy in range(-bw, bw + 1):
                    if dx != 0 or dy != 0:
                        draw.text((x + dx, y + dy), wtext, font=font, fill=border_color)
            draw.text((x, y), wtext, font=font, fill=color)
            x += w_w + 8

        out_path = self.temp_dir / f"caption_{hash((' '.join(words_list), highlight_idx))}.png"
        img.save(out_path, "PNG")
        # Cache result
        # Build key (words, highlight, size, padding)
        key = (tuple(words_list), int(highlight_idx), int(font_size), int(pad_x), int(pad_y))
        self._caption_png_cache[key] = (str(out_path), img_w, img_h)
        return self._caption_png_cache[key]

    def sanitize_text(self, text: str) -> str:
        """Sanitize text for safe rendering."""
        if not text:
            return ""

        # Remove control characters and limit length
        sanitized = text.strip()

        # Remove any characters that might cause issues
        sanitized = ''.join(char for char in sanitized if ord(char) >= 32 or char in '\n\r\t')

        # Limit length to prevent huge overlays
        if len(sanitized) > 50:
            sanitized = sanitized[:47] + "..."

        return sanitized

    def add_title_heading(self, input_video: str, output_video: str, folder_name: str):
        """Add title heading using ONLY the folder name, two words per line, with per-word coloring.

        - Keep outline/border for visibility
        - Keep current font size, line spacing, and vertical position
        - Words that are fully UPPERCASE in the folder name are yellow; others are white
        """
        if not folder_name:
            folder_name = "Compilation"

        # Split into words and group every 2 words per line
        words = folder_name.split()
        lines = [words[i:i+2] for i in range(0, len(words), 2)]
        self.safe_print(f"[INFO] Creating folder-name-only title with {len(lines)} line(s): {lines}")

        # Layout settings
        line_height = 90  # space between lines (unchanged)
        start_y = 60  # move title to the top of the screen

        # Get video dimensions for centering
        probe_cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", input_video]
        result = subprocess.run(probe_cmd, capture_output=True, text=True)
        try:
            streams = json.loads(result.stdout)["streams"]
            video_stream = next(s for s in streams if s["codec_type"] == "video")
            video_width = int(video_stream["width"])
        except Exception:
            video_width = self.width

        # Build overlays per word with color logic; then center each line
        title_overlays = []
        for i, line_words in enumerate(lines):
            y_pos = start_y + (i * line_height)

            # Create PNG for each word with color based on uppercase check
            word_pngs = []  # tuples of (path, width)
            for w in line_words:
                is_upper = w.isalpha() and (w == w.upper())
                color = "yellow" if is_upper else "white"
                # Use 8px horizontal padding and 27px vertical padding for visibility
                png = self.create_text_overlay_png(w, 75, color, "transparent", "italic", True, 8, 27)
                try:
                    from PIL import Image as _PILImage
                    with _PILImage.open(png) as _img:
                        width = _img.width
                except Exception:
                    width = 200
                word_pngs.append((png, width))

            # Compute total width with a small spacing between words
            gap = 8  # pixels between words (reduced)
            total_width = sum(w for (_, w) in word_pngs) + gap * (max(0, len(word_pngs) - 1))
            line_x = (video_width - total_width) // 2

            # Add overlays for words side-by-side
            x_cursor = line_x
            for (png, w) in word_pngs:
                title_overlays.append((png, x_cursor, y_pos))
                x_cursor += w + gap
            self.safe_print(f"  [INFO] Line {i+1} centered at X={line_x}, Y={y_pos}, words={line_words}")

        # Overlay all title word PNGs at once
        self.overlay_multiple_pngs_ffmpeg(input_video, output_video, title_overlays)
        print("[INFO] Folder-name-only title overlay complete")

        return str(output_video)

    def add_like_and_subscribe_outro(self, input_video: str, output_video: str, display_duration: float = 3.0):
        """Add 'Like and Subscribe!' message at the end of the video.

        Args:
            input_video: Path to input video file
            output_video: Path to output video file
            display_duration: How long to show the message in seconds (default: 3.0)
        """
        # Get video duration using ffprobe
        probe_cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", input_video]
        result = subprocess.run(probe_cmd, capture_output=True, text=True)

        try:
            format_info = json.loads(result.stdout)["format"]
            video_duration = float(format_info["duration"])
        except Exception as e:
            self.safe_print(f"[WARNING] Could not get video duration: {e}")
            # Fallback: just copy the video without the outro
            shutil.copy2(input_video, output_video)
            return

        # Calculate when to start showing the message (last N seconds)
        start_time = max(0, video_duration - display_duration)
        end_time = video_duration

        self.safe_print(f"[INFO] Adding 'Like and Subscribe!' message from {start_time:.2f}s to {end_time:.2f}s")

        # Create the "Like and Subscribe!" PNG overlay with bright yellow color and border
        like_subscribe_png = self.create_text_overlay_png(
            "LIKE and SUBSCRIBE!",
            font_size=90,
            text_color="yellow",
            bg_color="transparent",
            font_type="italic",
            add_border=True,
            padding_x=30,
            padding_y=30
        )

        # Get PNG dimensions for centering
        try:
            with Image.open(like_subscribe_png) as img:
                png_width = img.width
                png_height = img.height
        except Exception:
            png_width = 800
            png_height = 150

        # Center the message on screen
        x_pos = (self.width - png_width) // 2
        y_pos = (self.height - png_height) // 2

        # Create timed overlay configuration
        timed_overlays = [{
            "png": like_subscribe_png,
            "x": x_pos,
            "y": y_pos,
            "t0": start_time,
            "t1": end_time
        }]

        # Apply the timed overlay
        self._overlay_timeboxed_pngs_ffmpeg(input_video, output_video, timed_overlays)
        self.safe_print("[SUCCESS] 'Like and Subscribe!' message added to video")

    def process_clip(self, clip_path, index, descriptions=None, output_filename=None):
        """Process individual clip with blurred background and stacked numbers using Montserrat font."""
        print(f"[INFO] VIDEO {index+1} STARTING: {clip_path.name}")
        self.update_progress(f"Processing clip {index+1}: {clip_path.name}")
        processed_file = self.temp_dir / f"processed_{index}.mp4"

        # Create descriptions for this specific clip based on ranking
        # Clip 1 (index 0) = 5th place, Clip 2 (index 1) = 4th place, etc.
        # Descriptions should accumulate - once revealed, they stay visible
        if descriptions and len(descriptions) >= 5:
            # Create a list that accumulates descriptions based on clip index
            auto_descriptions = [""] * 5  # Start with empty descriptions

            # Define the random ranking order: 3,5,2,4,1
            ranking_order = [2, 4, 1, 3, 0]  # 0-indexed: 3rd, 5th, 2nd, 4th, 1st

            # For each clip, show all descriptions up to and including its ranking
            # Clip 0: show description at position 2 (3rd place in random order)
            # Clip 1: show descriptions at positions 2 and 4 (3rd and 5th place)
            # Clip 2: show descriptions at positions 2, 4, and 1 (3rd, 5th, and 2nd place)
            # etc.
            for i in range(index + 1):
                if i < len(descriptions):
                    position = ranking_order[i]  # Get the position in the random order
                    auto_descriptions[position] = descriptions[i]  # Place description at correct ranking position

            print(f"  [INFO] Clip {index+1} showing descriptions for positions: {[ranking_order[i]+1 for i in range(index+1)]}")
        else:
            # Fallback if no descriptions provided
            auto_descriptions = [""] * 5
            auto_descriptions[4-index] = f"Clip {index+1}"
            self.safe_print(f"  [INFO] Using fallback caption for clip {index+1}")

        self.safe_print(f"  [INFO] Final descriptions array: {auto_descriptions}")

        # First, create blurred background and overlay original video
        print(f"  [INFO] STEP 1: Creating blurred background for clip {index+1}")
        temp_file = self.temp_dir / f"temp_{index}.mp4"

        # Create blurred, zoomed background and overlay original video
        cmd = [
            "ffmpeg", "-y",
            "-i", str(clip_path),  # Input for background
            "-i", str(clip_path),  # Input for foreground
            "-filter_complex", f"""
            [0:v]scale={self.width*1.3}:{self.height*1.3}:force_original_aspect_ratio=increase,
            crop={self.width}:{self.height},
            boxblur=15:8[bg];
            [1:v]scale={self.width}:{self.height}:force_original_aspect_ratio=decrease,
            pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2+200:black@0[fg];
            [bg][fg]overlay=0:0
            """,
            "-c:v", "libx264",
            "-preset", "ultrafast",  # Use fastest encoding preset
            "-c:a", "aac",
            "-r", str(self.fps),
            str(temp_file)
        ]

        subprocess.run(cmd, check=True)
        print(f"  [SUCCESS] STEP 1 COMPLETE: Blurred background processed for clip {index+1}")

        # Now add the stacked numbers using the Inter font with auto-generated descriptions
        print(f"  [INFO] STEP 2: Adding stacked numbers for clip {index+1}")
        self.add_stacked_numbers(str(temp_file), str(processed_file), auto_descriptions, index)
        print(f"  [SUCCESS] STEP 2 COMPLETE: Stacked numbers added for clip {index+1}")

        # Detect captions only in the bottom portion of the foreground region
        # Use sticky detection: detect on first clip, reuse for rest of video
        try:
            fgx, fgy, fgw, fgh = self._compute_foreground_rect(str(clip_path))
            roi = (fgx, fgy, fgw, fgh)

            # Try to use sticky cached boxes if available
            boxes = None
            if self._caption_boxes_sticky and self._sticky_caption_boxes_norm is not None:
                # Reuse cached normalized boxes for this clip
                boxes = self._denormalize_boxes_from_roi(self._sticky_caption_boxes_norm, roi)
                self.safe_print(f"  [INFO] Reusing sticky caption boxes for clip {index+1}: {len(boxes)} box(es)")

            # If no sticky boxes, try to detect
            if boxes is None:
                boxes = self._detect_caption_boxes(
                    str(processed_file), sample_fps=3.0, bottom_ratio=0.45, roi=roi
                )
                self.safe_print(f"  [INFO] Detected {len(boxes)} caption box(es) in foreground bottom 45% for clip {index+1}")

                # If we found boxes and sticky mode is enabled, lock them in for future clips
                if self._caption_boxes_sticky and boxes:
                    self._sticky_caption_boxes_norm = self._normalize_boxes_to_roi(boxes, roi)
                    self._sticky_roi_size = (fgw, fgh)
                    self.safe_print(f"  [INFO] Locked sticky caption boxes from clip {index+1}: {len(boxes)} box(es)")

            # Apply inpainting if we have boxes AND blurring is enabled
            if boxes and self.blur_captions:
                self.safe_print(f"  [INFO] Caption box coords: {boxes}")
                filled_out = self._apply_caption_box_inpaint(
                    str(processed_file), boxes, radius=6, dilate_px=2, method="telea"
                )
                processed_file = Path(filled_out)
                self.safe_print(f"  [INFO] Applied caption box inpaint (content-aware, Telea) for clip {index+1}")
            elif boxes and not self.blur_captions:
                self.safe_print(f"  [INFO] Caption boxes detected but blurring is disabled; skipping inpaint for clip {index+1}")
            else:
                self.safe_print(f"  [INFO] No captions detected and no sticky boxes available; skipping inpaint for clip {index+1}")
        except Exception as e:
            self.safe_print(f"  [WARNING] Caption detection/inpaint failed: {e}")

        # Add title heading using folder name, then build karaoke captions
        print(f"  [INFO] STEP 3: Adding title heading for clip {index+1}")
        final_file = self.temp_dir / f"final_{index}.mp4"
        self.add_title_heading(str(processed_file), str(final_file), str(output_filename) if output_filename else "compilation")
        print(f"  [SUCCESS] STEP 3 COMPLETE: Title heading added for clip {index+1}")

        # Build karaoke captions (per-word highlight, censored) with single-line, up-to-4-word chunks
        if self.enable_karaoke_captions:
            try:
                segments = self._transcribe_segments_with_words(str(final_file))
                if segments:
                    fgx, fgy, fgw, fgh = self._compute_foreground_rect(str(clip_path))
                    baseline_y = fgy + fgh - int(0.08 * fgh)  # ~8% above bottom

                    timed_overlays = []
                    max_gap_s = 0.75  # break chunk if next word starts after this gap from previous word
                    for seg in segments:
                        words = seg["words"]
                        display_words = [self._censor_word_if_profane(w["text"]) for w in words]

                        i = 0
                        while i < len(words):
                            # Start a new chunk with the current word
                            chunk_words = [words[i]]
                            chunk_display = [display_words[i]]
                            j = i

                            # Add up to 3 more words if they are close enough in time
                            while (j + 1 < len(words)) and (len(chunk_words) < 4):
                                gap = float(words[j + 1]["start"]) - float(words[j]["end"])
                                if gap > max_gap_s:
                                    break
                                chunk_words.append(words[j + 1])
                                chunk_display.append(display_words[j + 1])
                                j += 1

                            # Emit per-word overlays for this chunk (always one line)
                            for idx, w in enumerate(chunk_words):
                                png, w_png, h_png = self._create_caption_overlay_png(chunk_display, highlight_idx=idx)
                                x = fgx + (fgw - w_png) // 2
                                y = baseline_y - h_png // 2 - 50  # Move captions 50px up
                                timed_overlays.append({"png": png, "x": x, "y": y, "t0": w["start"], "t1": w["end"]})

                            i = j + 1

                    if timed_overlays:
                        captioned_out = str(self.temp_dir / f"captioned_{Path(final_file).stem}.mp4")
                        self._overlay_timeboxed_pngs_ffmpeg(str(final_file), captioned_out, timed_overlays)
                        final_file = Path(captioned_out)
                        print(f"  [INFO] Captions added (karaoke, 4-word chunks) for clip {index+1}")
                else:
                    self.safe_print("  [INFO] Captions unavailable (ASR not installed or failed)")
            except Exception as e:
                self.safe_print(f"  [WARNING] Caption overlay failed: {e}")
        else:
            self.safe_print(f"  [INFO] Karaoke captions disabled; skipping caption overlay for clip {index+1}")

        print(f"[INFO] VIDEO {index+1} COMPLETED: {clip_path.name}")
        return str(final_file)

    def add_stacked_numbers(self, input_video: str, output_video: str, descriptions: list = None, clip_index: int = 0):
        """Add stacked numbers 1-5 in bottom third with selective descriptions using PNG overlays."""
        # Calculate positions for rankings; move them 400px down
        number_x = 20  # Almost touching left edge, just 20px margin
        number_y_start = 150  # Start near top baseline
        number_y_end = 450   # End 300px down from baseline
        rankings_offset = 200  # move rankings block down by 200px
        total_height = number_y_end - number_y_start
        number_spacing = total_height // 4 + 26  # Divide space evenly between 5 numbers + 26pts extra spacing

        # Create PNG overlays for numbers using Montserrat-Black font
        print(f"[INFO] Creating number PNG overlays for video {clip_index+1}")
        number_png_files = []

        for i in range(5):
            y_pos = number_y_start + rankings_offset + (i * number_spacing)
            number_text = f"{i+1}."

            # Define colors based on ranking position
            # Position 0 = 1st place (yellow), Position 1 = 2nd place (silver), etc.
            ranking_colors = ["yellow", "silver", "bronze", "white", "white"]
            number_color = ranking_colors[i]

            # Create PNG overlay for number using Montserrat-Black font with border
            number_png = self.create_text_overlay_png(number_text, 54, number_color, "transparent", "black", True)
            number_png_files.append((number_png, number_x, y_pos))
            print(f"  [INFO] Created number {i+1} PNG ({number_color}) at position ({number_x}, {y_pos})")

        # Start with the input video
        current_video = str(input_video)

        # Collect all PNG overlays (numbers + selective descriptions)
        all_overlays = []

        # Add number overlays
        for png_file, x_pos, y_pos in number_png_files:
            all_overlays.append((png_file, x_pos, y_pos))

        # Add SELECTIVE description overlays based on clip index
        print(f"  [INFO] Adding selective descriptions for video {clip_index+1}")

        # Define the random ranking order: 3,5,2,4,1
        ranking_order = [2, 4, 1, 3, 0]  # 0-indexed: 3rd, 5th, 2nd, 4th, 1st

        for i in range(5):
            # Determine if this description should be visible for this clip
            # Clip 0 (1st vid): show description at position 2 (3rd place in random order)
            # Clip 1 (2nd vid): show descriptions at positions 2 and 4 (3rd and 5th place)
            # Clip 2 (3rd vid): show descriptions at positions 2, 4, and 1 (3rd, 5th, and 2nd place)
            # etc.
            # Check if this position should be revealed based on the random ranking order
            position_in_order = ranking_order.index(i)  # Find when this position gets revealed
            should_show = clip_index >= position_in_order

            if should_show and descriptions and i < len(descriptions) and descriptions[i].strip():
                y_pos = number_y_start + rankings_offset + (i * number_spacing) + 5 - 25 + 7  # Move descriptions down by 7px (net -18px)
                desc_x = number_x + 100  # 100 units right of numbers

                # Set description color based on ranking
                ranking_colors = ["yellow", "silver", "bronze", "white", "white"]
                desc_color = ranking_colors[i]

                self.safe_print(f"  [INFO] Adding description {i+1}: '{descriptions[i]}' at position ({desc_x}, {y_pos}) with color {desc_color}")

                # Create PNG overlay for description with ranking-based color (increase vertical padding by 10px)
                png_file = self.create_text_overlay_png(descriptions[i], 54, desc_color, "transparent", "italic", True, padding_y=30)
                all_overlays.append((png_file, desc_x, y_pos))
            else:
                print(f"  [INFO] Skipping description {i+1}: not yet revealed or empty")

        # Overlay all PNGs at once (much more efficient!)
        print(f"  [INFO] STEP 2A: Overlaying {len(all_overlays)} PNGs for clip {clip_index+1}")
        self.overlay_multiple_pngs_ffmpeg(current_video, output_video, all_overlays)
        print(f"  [SUCCESS] STEP 2A COMPLETE: Overlaid {len(all_overlays)} PNGs for clip {clip_index+1}")

        print(f"[INFO] STACKED NUMBERS COMPLETE for video {clip_index+1}")


    def combine_audio_properly(self, video_file):
        """Combine audio from all clips properly."""
        self.update_progress("Processing audio...")
        final_file = self.temp_dir / "final_with_audio.mp4"

        # Check if the input video has audio
        probe_cmd = [
            "ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams",
            video_file
        ]
        result = subprocess.run(probe_cmd, capture_output=True, text=True)

        try:
            streams = json.loads(result.stdout)["streams"]
            has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
        except Exception:
            has_audio = False

        if has_audio:
            # Just copy the video as-is since it already has audio from the clips
            cmd = [
                "ffmpeg", "-y",
                "-i", video_file,
                "-c", "copy",
                str(final_file)
            ]
        else:
            # If no audio, create a silent audio track
            cmd = [
            "ffmpeg", "-y",
            "-i", video_file,
                "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
            "-c:v", "copy",
            "-c:a", "aac",
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-shortest",
            str(final_file)
        ]

        subprocess.run(cmd, check=True)
        return str(final_file)

    def create_simple_outro(self):
        """Create a simple outro frame."""
        outro_file = self.temp_dir / "outro.png"

        # Create a simple white frame with text
        img = Image.new("RGB", (self.width, self.height), "white")
        draw = ImageDraw.Draw(img)

        # Add simple text
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None

        text = "Thanks for watching!"
        if font:
            bbox = font.getbbox(text)
            text_width = bbox[2] - bbox[0]
            text_height = bbox[3] - bbox[1]
            x = (self.width - text_width) // 2
            y = (self.height - text_height) // 2
            draw.text((x, y), text, fill="black", font=font)
        else:
            draw.text((self.width//2, self.height//2), text, fill="black")

        img.save(outro_file, "PNG")
        return str(outro_file)

    # ----------------------
    # Profanity muting logic
    # ----------------------
    def _normalize_token(self, token: str) -> str:
        if not token:
            return ""
        # Lowercase, strip diacritics and punctuation around word
        token = token.lower()
        token = unicodedata.normalize('NFKD', token)
        token = ''.join([c for c in token if not unicodedata.combining(c)])
        # Keep alnum and underscore within token
        token = ''.join(ch for ch in token if ch.isalnum() or ch == '_')
        return token

    def _is_profane(self, norm_token: str) -> bool:
        if not norm_token:
            return False
        # Whole-word list plus curated compounds; no leetspeak
        return norm_token in self._profanity_set

    def _merge_intervals(self, intervals, pad: float):
        if not intervals:
            return []
        # Apply padding and merge overlapping
        padded = [(max(0.0, s - pad), e + pad) for (s, e) in intervals]
        padded.sort(key=lambda x: x[0])
        merged = [padded[0]]
        for s, e in padded[1:]:
            last_s, last_e = merged[-1]
            if s <= last_e + 1e-3:
                merged[-1] = (last_s, max(last_e, e))
            else:
                merged.append((s, e))
        return merged

    def _transcribe_words(self, media_path: str):
        """Return list of (word, start, end). Uses faster-whisper if available; fallback none."""
        try:
            from faster_whisper import WhisperModel
        except Exception:
            self.safe_print("[WARNING] faster-whisper not installed; skipping profanity muting")
            return None
        try:
            model = WhisperModel("base", device="cpu", compute_type="int8")
            # Force English to reduce language mis-detections
            segments, info = model.transcribe(media_path, word_timestamps=True, language="en")
            words = []
            for seg in segments:
                if hasattr(seg, 'words') and seg.words:
                    for w in seg.words:
                        if w.word is not None and w.start is not None and w.end is not None:
                            words.append((w.word, float(w.start), float(w.end)))
            return words
        except Exception as e:
            self.safe_print(f"[WARNING] Transcription failed: {e}")
            return None

    def _collect_mute_intervals(self, media_path: str):
        words = self._transcribe_words(media_path)
        if not words:
            return []
        intervals = []
        match_count = 0
        for token, start, end in words:
            norm = self._normalize_token(token)
            if self._is_profane(norm):
                intervals.append((start, end))
                match_count += 1
        merged = self._merge_intervals(intervals, self.mute_padding_s)
        self.safe_print(f"[INFO] Profanity matches: {match_count} word(s); merged into {len(merged)} interval(s)")
        return merged

    def _mute_profanities_audio(self, input_video_path: str) -> str:
        """Return path to cleaned video with profanities muted. If transcription unavailable, passthrough."""
        intervals = self._collect_mute_intervals(input_video_path)
        if not intervals:
            # No changes needed
            return input_video_path
        # Build enable expression (use filter enable= to reliably toggle muting)
        enable_expr = "+".join([f"between(t,{s:.3f},{e:.3f})" for s, e in intervals])
        # Use eval=frame to evaluate per-frame and apply during enabled windows
        af_arg = f"volume=0:eval=frame:enable='{enable_expr}'"
        self.safe_print(f"[INFO] FFmpeg -af: {af_arg}")
        output_path = str(self.temp_dir / f"cleaned_{Path(input_video_path).stem}.mp4")
        # Use -af for a simple audio-only filter to avoid label mapping issues on Windows
        cmd = [
            "ffmpeg", "-y",
            "-i", input_video_path,
            "-c:v", "copy",
            "-af", af_arg,
            "-c:a", "aac",
            output_path
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            return output_path
        except subprocess.CalledProcessError as e:
            self.safe_print("[WARNING] FFmpeg mute failed, passing through original")
            try:
                if e.stderr:
                    self.safe_print(e.stderr)
            except Exception:
                pass
            return input_video_path
        except Exception as e:
            self.safe_print(f"[WARNING] FFmpeg mute failed (unexpected), passing through original: {e}")
            return input_video_path

    def generate_video(self, input_folder, output_folder, descriptions=None):
        """Main method to generate multiple video compilations."""
        try:
            self.update_progress("Starting video compilation...")

            # Clear sticky caption cache at the start of each new video generation
            self._sticky_caption_boxes_norm = None
            self._sticky_roi_size = None

            # Set the input folder and output folder
            self.input_folder = Path(input_folder)
            self.output_folder = Path(output_folder)

            # Find all MP4 files
            mp4_files = self.find_mp4_files()
            sorted_files = sorted(mp4_files)

            # Calculate how many complete batches of 5 we can make
            num_compilations = len(sorted_files) // 5

            self.update_progress(f"Found {len(sorted_files)} clips, creating {num_compilations} videos (each with 5 clips)")

            # Generate each compilation
            successful_compilations = 0
            for batch_index in range(num_compilations):
                self.update_progress(f"Creating video {batch_index + 1}/{num_compilations}...")

                # Get the next 5 clips for this batch
                start_index = batch_index * 5
                selected_clips = sorted_files[start_index:start_index + 5]

                # Create output filename for this batch
                batch_output = self.output_folder / f"compilation_part{batch_index + 1}.mp4"

                # Use provided manual descriptions, one per line; blanks allowed
                if descriptions is not None and isinstance(descriptions, list):
                    batch_captions = []
                    for i in range(5):
                        idx = start_index + i
                        if idx < len(descriptions):
                            batch_captions.append(descriptions[idx] if descriptions[idx] is not None else "")
                        else:
                            batch_captions.append("")
                    self.safe_print(f"[INFO] Using manual descriptions for batch {batch_index + 1}")
                else:
                    # Fallback placeholders
                    batch_captions = [f"Clip {i+1}" for i in range(5)]
                    self.safe_print("[INFO] No manual descriptions provided; using placeholders")

                # Process all clips in this batch with all captions
                processed_files = []
                print(f"[INFO] BATCH {batch_index + 1}: Processing {len(selected_clips)} clips")
                for i, clip_path in enumerate(selected_clips):
                    print(f"  [INFO] Processing clip {i+1}: {clip_path.name}")
                    # Process the clip with all batch captions
                    # Extract folder name from output folder for title generation
                    output_folder_name = self.output_folder.name
                    processed_clip = self.process_clip(clip_path, i, batch_captions, output_folder_name)
                    processed_files.append(processed_clip)

                    # Check duration of processed clip
                    try:
                        probe_cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", processed_clip]
                        result = subprocess.run(probe_cmd, capture_output=True, text=True)
                        duration = json.loads(result.stdout)["format"]["duration"]
                        print(f"    [INFO] Clip {i+1} duration: {float(duration):.2f} seconds")
                    except Exception:
                        print(f"    [INFO] Could not get duration for clip {i+1}")
                print(f"  [SUCCESS] Batch {batch_index + 1}: {len(processed_files)} clips processed")

                # Create concat file for this batch
                concat_file = self.create_concat_file(processed_files)
                print(f"  [INFO] Concatenating {len(processed_files)} clips into final video")

                # Concatenate all videos in this batch
                temp_output = self.temp_dir / f"temp_output_batch_{batch_index}.mp4"
                cmd = [
                "ffmpeg", "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", concat_file,
                "-c:v", "libx264",
                "-c:a", "aac",
                "-preset", "fast",
                "-crf", "23",
                str(temp_output)
            ]

                subprocess.run(cmd, check=True, capture_output=True)
                print(f"  [SUCCESS] Concatenation complete for batch {batch_index + 1}")

                # Check final video duration
                try:
                    probe_cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(temp_output)]
                    result = subprocess.run(probe_cmd, capture_output=True, text=True)
                    duration = json.loads(result.stdout)["format"]["duration"]
                    print(f"  [INFO] Final video duration: {float(duration):.2f} seconds")
                except Exception:
                    print("  [INFO] Could not get final video duration")

                # Post-process audio to mute profanities (silent bleep)
                if self.mute_profanity:
                    cleaned_output = self._mute_profanities_audio(str(temp_output))
                    self.safe_print(f"[INFO] Profanity muting applied for batch {batch_index + 1}")
                else:
                    cleaned_output = str(temp_output)
                    self.safe_print(f"[INFO] Profanity muting disabled; skipping audio filtering for batch {batch_index + 1}")

                # Add "Like and Subscribe!" message at the end
                final_output = self.temp_dir / f"final_with_outro_{batch_index}.mp4"
                self.add_like_and_subscribe_outro(str(cleaned_output), str(final_output), display_duration=3.0)

                # Copy final result with outro to batch output
                shutil.copy2(str(final_output), batch_output)

                # Print transcript for verification (best-effort)
                try:
                    self.safe_print(f"[INFO] Generating transcript for {batch_output.name}...")
                    words_for_log = self._transcribe_words(str(batch_output))
                    if words_for_log:
                        self.safe_print(f"[INFO] Transcript words: {len(words_for_log)}")
                    else:
                        self.safe_print("[INFO] Transcript unavailable (ASR not installed or failed)")
                except Exception as e:
                    self.safe_print(f"[WARNING] Transcript print failed: {e}")
                successful_compilations += 1

                self.update_progress(f"Completed video {batch_index + 1}/{num_compilations}")

            self.update_progress(f"Video compilation completed! Created {successful_compilations} videos")

            # Cleanup
            shutil.rmtree(self.temp_dir)

            return True

        except Exception as e:
            print(f"ERROR: {str(e)}")
            import traceback
            traceback.print_exc()
            return False

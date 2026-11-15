"""Boundary inspection and non-destructive clip export screen."""
from pathlib import Path
import os
import tkinter as tk
from tkinter import messagebox
import customtkinter as ctk
from PIL import Image
from ...models import Boundary
from ...config import OUTPUT_DIRECTORY, PREVIEW_DIRECTORY
from ...processing.media import format_time, probe_video
from ..theme import SIDE, TEXT, MUTED, ACCENT

class ReviewPage:
    @staticmethod
    def seconds_from_text(text):
        value = text.strip()
        parts = value.split(":")
        try:
            if len(parts) == 1:
                seconds = float(value)
            elif len(parts) in (2, 3):
                seconds = 0.0
                for part in parts:
                    seconds = seconds * 60 + float(part)
            else:
                raise ValueError()
            if seconds < 0:
                raise ValueError()
            return seconds
        except ValueError:
            raise ValueError("Use seconds (25.4) or minutes:seconds (01:25.4).")

    def review_page(self):
        panel = self.panel(
            "Find complete moments automatically",
            "Fast uses visual/audio cues. Smart also compares dialogue continuity and visual context; no forced cuts.")
        source_row = ctk.CTkFrame(panel, fg_color="transparent")
        source_row.pack(fill="x", padx=24, pady=(0, 18))
        source_name = str(self.source_file) if self.source_file else "No video loaded"
        ctk.CTkLabel(source_row, text=source_name[-95:], text_color=TEXT,
                     font=("Segoe UI", 13), anchor="w").pack(side="left", fill="x", expand=True)
        self.button(source_row, "Choose file", self.open_local_video,
                    secondary=True, width=115).pack(side="right")
        control_row = ctk.CTkFrame(panel, fg_color="transparent")
        control_row.pack(fill="x", padx=24, pady=(0, 20))
        for text, default, attr in [
            ("Min seconds", "5", "min_entry"),
            ("Target seconds", "15", "target_entry"),
            ("Max seconds", "35", "max_entry")]:
            chunk = ctk.CTkFrame(control_row, fg_color="transparent")
            chunk.pack(side="left", padx=(0, 14))
            ctk.CTkLabel(chunk, text=text.upper(), text_color=MUTED,
                         font=("Segoe UI", 10, "bold")).pack(anchor="w")
            widget = self._input(chunk, width=106)
            widget.insert(0, default)
            widget.pack()
            setattr(self, attr, widget)
        self.button(control_row, "Analyze moments", self.detect_moments,
                    width=190).pack(side="left", padx=5, pady=(14, 0))

        mode_row = ctk.CTkFrame(panel, fg_color="transparent")
        mode_row.pack(fill="x", padx=24, pady=(0, 12))
        ctk.CTkLabel(mode_row, text="DETECTION MODE", text_color=MUTED,
                     font=("Segoe UI", 10, "bold")).pack(side="left", padx=(0, 12))
        mode_select = ctk.CTkSegmentedButton(
            mode_row, values=["Fast", "Smart"], width=185,
            command=lambda mode: setattr(self, "detection_mode", mode))
        mode_select.pack(side="left", padx=(0, 15))
        mode_select.set(self.detection_mode)
        ctk.CTkLabel(mode_row, text="Speech model", text_color=MUTED,
                     font=("Segoe UI", 11)).pack(side="left", padx=(0, 7))
        speech_model = ctk.CTkOptionMenu(
            mode_row, values=["base", "small", "medium"], width=110,
            command=lambda value: setattr(self, "whisper_model", value))
        speech_model.pack(side="left")
        speech_model.set(self.whisper_model)

        consent_row = ctk.CTkFrame(panel, fg_color="transparent")
        consent_row.pack(fill="x", padx=24, pady=(0, 19))
        self.cloud_review_variable = tk.BooleanVar(value=self.use_cloud_review)
        ctk.CTkCheckBox(
            consent_row, text="Optional AI review of uncertain cuts (OpenRouter)",
            variable=self.cloud_review_variable,
            command=lambda: setattr(
                self, "use_cloud_review", bool(self.cloud_review_variable.get())),
            font=("Segoe UI", 12), text_color=MUTED, width=400,
            checkbox_width=20, checkbox_height=20).pack(side="left")
        ctk.CTkLabel(
            consent_row, text="Off by default. Sends selected frames and short transcript excerpts.",
            text_color=MUTED, font=("Segoe UI", 10)).pack(side="left", padx=8)

        if self.source_file:
            panel = self.panel("Visual review", "Scrub through the source, inspect a frame and add a cut at the playhead.")
            self.frame_preview = ctk.CTkLabel(
                panel, text="Select Preview frame to inspect this moment",
                text_color=MUTED, font=("Segoe UI", 13),
                width=620, height=180, fg_color=SIDE, corner_radius=10)
            self.frame_preview.pack(fill="x", padx=24, pady=(0, 10))
            if self.preview_image is not None:
                self.frame_preview.configure(image=self.preview_image, text="")
            slider_row = ctk.CTkFrame(panel, fg_color="transparent")
            slider_row.pack(fill="x", padx=24, pady=(0, 8))
            self.time_display = ctk.CTkLabel(slider_row, text=format_time(self.playhead),
                                              text_color=ACCENT, font=("Segoe UI", 12, "bold"))
            self.time_display.pack(side="right")
            self.slider = ctk.CTkSlider(
                slider_row, from_=0, to=max(self.duration, 1),
                button_color=ACCENT, progress_color=ACCENT,
                command=self.on_scrub)
            self.slider.pack(side="left", fill="x", expand=True, padx=(0, 18))
            self.slider.set(self.playhead)
            actions = ctk.CTkFrame(panel, fg_color="transparent")
            actions.pack(fill="x", padx=24, pady=(0, 18))
            self.button(actions, "Preview frame", self.preview_frame, secondary=True,
                        width=135).pack(side="left", padx=(0, 10))
            self.button(actions, "Play 10 seconds", self.play_near_playhead,
                        secondary=True, width=145).pack(side="left", padx=(0, 10))
            self.button(actions, "Add cut here", self.add_at_playhead,
                        width=130).pack(side="left")

        panel = self.panel(f"Proposed clip boundaries  /  {len(self.boundaries)}",
                           "Heuristic rankings, not AI confidence. Review each boundary before exporting.")
        for boundary in self.boundaries:
            row = ctk.CTkFrame(panel, fg_color=SIDE, corner_radius=9)
            row.pack(fill="x", padx=24, pady=3)
            ctk.CTkLabel(row, text=f"{format_time(boundary.seconds)}    {boundary.score}/100",
                         text_color=ACCENT, font=("Segoe UI", 13, "bold"),
                         width=160, anchor="w").pack(side="left", padx=12, pady=9)
            ctk.CTkLabel(row, text=boundary.evidence, text_color=MUTED,
                         font=("Segoe UI", 12), anchor="w").pack(
                             side="left", fill="x", expand=True)
            self.button(row, "Inspect", lambda s=boundary.seconds: self.inspect(s),
                        secondary=True, width=78, height=32).pack(side="right", padx=4)
            self.button(row, "Remove", lambda s=boundary.seconds: self.remove_cut(s),
                        secondary=True, width=78, height=32).pack(side="right", padx=(3, 8))

        if self.detection_mode == "Smart" and self.candidates:
            uncertain = sorted(
                (c for c in self.candidates if 38 <= c.score < 56 and
                 not any(abs(c.seconds - b.seconds) < 1 for b in self.boundaries)),
                key=lambda c: c.score, reverse=True)[:8]
            if uncertain:
                ctk.CTkLabel(
                    panel, text="UNCERTAIN BOUNDARIES — INSPECT BEFORE ADDING",
                    text_color=TEXT, font=("Segoe UI", 11, "bold")
                ).pack(anchor="w", padx=24, pady=(13, 6))
                for suggestion in uncertain:
                    item = ctk.CTkFrame(panel, fg_color=SIDE, corner_radius=8)
                    item.pack(fill="x", padx=24, pady=3)
                    ctk.CTkLabel(
                        item, text=f"{format_time(suggestion.seconds)}  ·  {suggestion.score}/100",
                        text_color=MUTED, width=160, anchor="w"
                    ).pack(side="left", padx=12, pady=7)
                    ctk.CTkLabel(
                        item, text=suggestion.evidence, text_color=MUTED,
                        font=("Segoe UI", 11)
                    ).pack(side="left", fill="x", expand=True)
                    self.button(
                        item, "Inspect",
                        lambda s=suggestion.seconds: self.inspect(s),
                        secondary=True, width=75, height=30
                    ).pack(side="right", padx=3)
                    self.button(
                        item, "Add cut",
                        lambda s=suggestion.seconds: self._add_cut(s),
                        secondary=True, width=78, height=30
                    ).pack(side="right", padx=3)

        edit = ctk.CTkFrame(panel, fg_color="transparent")
        edit.pack(fill="x", padx=24, pady=14)
        self.manual_cut = self._input(edit, "Cut at 00:24.50", width=185)
        self.manual_cut.pack(side="left", padx=(0, 10))
        self.button(edit, "Add timestamp", self.add_manual_cut,
                    secondary=True, width=145).pack(side="left")
        export = ctk.CTkFrame(panel, fg_color="transparent")
        export.pack(fill="x", padx=24, pady=(0, 24))
        self.button(export, "Export clips", self.export_clips, width=190).pack(side="left")
        ctk.CTkLabel(export, text="Each export creates a new folder; earlier clips are preserved.",
                     text_color=MUTED, font=("Segoe UI", 11)).pack(side="left", padx=14)

    def on_scrub(self, value):
        self.playhead = float(value)
        self.time_display.configure(text=format_time(self.playhead))

    def detect_moments(self):
        if not self.source_file:
            messagebox.showinfo("Video missing", "Choose or download a source video.")
            return
        try:
            minimum, target, maximum = (float(e.get()) for e in (
                self.min_entry, self.target_entry, self.max_entry))
        except ValueError:
            messagebox.showerror("Invalid durations", "Enter numeric durations.")
            return
        mode = self.detection_mode.lower()
        cloud = self.use_cloud_review and mode == "smart"
        if cloud:
            if not os.environ.get("OPENROUTER_API_KEY"):
                messagebox.showerror(
                    "Cloud review isn't configured",
                    "Set OPENROUTER_API_KEY in the environment before launching the app. "
                    "Alternatively, uncheck cloud review for fully local analysis.")
                return
            if not messagebox.askyesno(
                    "Send limited video context to OpenRouter?",
                    "AI review sends two small video frames and brief dialogue "
                    "snippets for up to 8 ambiguous boundaries. This may incur API "
                    "charges. No full video is uploaded. Continue?"):
                return
        model = self.whisper_model
        self.start_job(
            "Analyzing complete moments...",
            lambda log: self.workflow.analyze(
                self.source_file, minimum, target, maximum, log,
                mode=mode, use_cloud=cloud, whisper_model=model),
            self.detect_done)

    def detect_done(self, result):
        self.duration, self.boundaries, self.candidates = result
        self.playhead = 0
        self.preview_image = None
        self.show_page("Review")

    def inspect(self, seconds):
        self.playhead = seconds
        self.preview_frame()

    def preview_frame(self):
        if not self.source_file:
            return
        filename = PREVIEW_DIRECTORY / "review_frame.jpg"
        self.start_job(
            "Rendering preview frame...",
            lambda log: self.workflow.capture_preview(
                self.source_file, self.playhead, filename),
            self.preview_done)

    def preview_done(self, filename):
        picture = Image.open(filename).copy()
        picture.thumbnail((790, 300))
        self.preview_image = ctk.CTkImage(light_image=picture, dark_image=picture, size=picture.size)
        self.show_page("Review")

    def play_near_playhead(self):
        if not self.source_file:
            return
        try:
            self.workflow.play_preview(self.source_file, self.playhead)
        except OSError as exc:
            messagebox.showerror("Preview unavailable", str(exc))

    def add_at_playhead(self):
        self._add_cut(self.playhead)

    def add_manual_cut(self):
        try:
            second = self.seconds_from_text(self.manual_cut.get())
            self._add_cut(second)
        except ValueError as exc:
            messagebox.showerror("Invalid cut", str(exc))

    def _add_cut(self, second):
        if self.duration <= 0:
            try:
                self.duration, _ = probe_video(self.source_file)
            except (ValueError, FileNotFoundError, RuntimeError) as exc:
                messagebox.showerror("Invalid video", str(exc))
                return
        if not 0.2 < second < self.duration-.2:
            messagebox.showwarning("Out of range", "Cut must fall inside the video duration.")
            return
        if any(abs(b.seconds - second) < .2 for b in self.boundaries):
            messagebox.showinfo("Duplicate cut", "A cut already exists here.")
            return
        self.boundaries.append(Boundary(second, 100, "manually confirmed"))
        self.boundaries.sort(key=lambda b: b.seconds)
        evidence = min(self.candidates, key=lambda c: abs(c.seconds-second)).evidence if (
            self.candidates and min(abs(c.seconds-second) for c in self.candidates) <= 1.5
        ) else "manually confirmed"
        if self.source_file:
            self.workflow.record_boundary_feedback(
                self.source_file, second, evidence, accepted=True)
        self.show_page("Review")

    def remove_cut(self, second):
        removed = [b for b in self.boundaries if b.seconds == second]
        if removed and self.source_file:
            self.workflow.record_boundary_feedback(
                self.source_file, second, removed[0].evidence, accepted=False)
        self.boundaries = [b for b in self.boundaries if b.seconds != second]
        self.show_page("Review")

    def export_clips(self):
        if not self.source_file:
            messagebox.showinfo("Choose video", "Load a source first.")
            return
        if not self.boundaries:
            if not messagebox.askyesno("No cuts", "Export the entire video as one clip?"):
                return
        cuts = [b.seconds for b in self.boundaries]
        output = OUTPUT_DIRECTORY / self.source_file.stem
        self.start_job("Exporting selected clips...",
                       lambda log: self.workflow.export(self.source_file, cuts, output, log),
                       self.export_done)

    def export_done(self, path):
        self.clips_folder = Path(path)
        messagebox.showinfo("Clips exported", f"Clips are ready:\n{path}")
        self.show_page("Create")

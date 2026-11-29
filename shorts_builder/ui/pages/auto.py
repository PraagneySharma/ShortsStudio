"""Top 5 from YouTube's "most replayed" heatmap: pick, review with a side preview, render."""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk
from PIL import Image

from ...config import PREVIEW_DIRECTORY
from ...processing.media import format_time
from ...rendering.fast_render import PLAY_ORDER
from ...services.heatmap import NoHeatmapError
from ..theme import SIDE, SUBTLE, TEXT, MUTED, ACCENT, ACCENT_HOVER


class AutoPage:
    auto_project = None
    auto_focus = 0
    auto_url = ""
    auto_key = ""

    # ------------------------------------------------------------ layout
    def auto_page(self):
        panel = self.panel(
            "Top 5 from the most replayed parts",
            "Uses YouTube's replay heatmap to pick the five hottest moments, downloads only "
            "those parts, then writes a Top 5 title and a hook caption for each clip.")
        ctk.CTkLabel(panel, text="YOUTUBE LINK", text_color=MUTED,
                     font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=24)
        row = ctk.CTkFrame(panel, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(5, 12))
        self.auto_url_entry = self._input(row, "https://www.youtube.com/watch?v=...", 560)
        self.auto_url_entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        url = self.auto_url or (self.selected_video or {}).get("url", "")
        self.auto_url_entry.insert(0, url)
        self.button(row, "Find top moments", self.auto_find, width=170).pack(side="left")

        key_row = ctk.CTkFrame(panel, fg_color="transparent")
        key_row.pack(fill="x", padx=24, pady=(0, 10))
        ctk.CTkLabel(key_row, text="OPENROUTER KEY", text_color=MUTED,
                     font=("Segoe UI", 10, "bold")).pack(side="left", padx=(0, 10))
        self.auto_key_entry = ctk.CTkEntry(key_row, show="•", width=330, height=36,
                                           placeholder_text="optional, or set OPENROUTER_API_KEY")
        self.auto_key_entry.pack(side="left")
        if self.auto_key:
            self.auto_key_entry.insert(0, self.auto_key)
        has_env = bool(os.environ.get("OPENROUTER_API_KEY", "").strip())
        ctk.CTkLabel(key_row, text=("Using OPENROUTER_API_KEY from your environment."
                                    if has_env and not self.auto_key else
                                    "Kept in memory only. Without a key you get simple captions to edit."),
                     text_color=MUTED, font=("Segoe UI", 10)).pack(side="left", padx=10)

        self.auto_rights_var = tk.BooleanVar(value=self.rights_confirmed)
        ctk.CTkCheckBox(
            panel, text="I confirm I have permission or rights to reuse this source footage.",
            variable=self.auto_rights_var,
            command=lambda: setattr(self, "rights_confirmed", bool(self.auto_rights_var.get())),
            text_color=MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER).pack(
                anchor="w", padx=24, pady=(0, 20))

        if self.auto_project:
            self._auto_review_panel()

        panel = self.panel("Output", "Your finished file stays on your computer until you upload it.")
        ctk.CTkLabel(panel, text=str(self.exported_video) if self.exported_video else
                     "No rendered video yet.", text_color=TEXT, font=("Segoe UI", 12),
                     wraplength=750).pack(anchor="w", padx=24, pady=(0, 14))
        self.button(panel, "Go to publishing", lambda: self.show_page("Publish"),
                    secondary=True, width=195).pack(anchor="w", padx=24, pady=(0, 24))

    def _auto_review_panel(self):
        project = self.auto_project
        panel = self.panel(
            f"Review  /  {project.video_title[:70]}",
            f"Plays as rank {', '.join(map(str, PLAY_ORDER))} (most replayed last). "
            f"Tick exactly five clips. Transcript: {project.transcript_source or 'none'}"
            f"{'  ·  Captions by ' + project.model if project.model else ''}.")
        ctk.CTkLabel(panel, text="TITLE (TOP OF SCREEN)", text_color=MUTED,
                     font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=24)
        self.auto_title_entry = self._input(panel, "e.g. Top 5 StableRonaldo FUNNIEST Moments", 700)
        self.auto_title_entry.pack(fill="x", padx=24, pady=(5, 14))
        self.auto_title_entry.insert(0, project.title)

        body = ctk.CTkFrame(panel, fg_color="transparent")
        body.pack(fill="x", padx=18, pady=(0, 10))
        body.grid_columnconfigure(0, weight=3)
        body.grid_columnconfigure(1, weight=2)
        clips = ctk.CTkFrame(body, fg_color="transparent")
        clips.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        side = ctk.CTkFrame(body, fg_color=SIDE, corner_radius=10)
        side.grid(row=0, column=1, sticky="nsew")

        self.auto_caption_entries = {}
        selected = {id(m) for m in project.selected}
        top_heat = max((m.heat for m in project.candidates), default=1) or 1
        for index, moment in enumerate(project.candidates):
            chosen = id(moment) in selected
            row = ctk.CTkFrame(clips, fg_color=SUBTLE if index == self.auto_focus else SIDE,
                               corner_radius=9)
            row.pack(fill="x", pady=3)
            variable = tk.BooleanVar(value=chosen)
            ctk.CTkCheckBox(row, text="", variable=variable, width=24,
                            fg_color=ACCENT, hover_color=ACCENT_HOVER,
                            command=lambda m=moment, v=variable: self.auto_toggle(m, v.get())
                            ).pack(side="left", padx=(10, 2), pady=8)
            label = f"#{moment.rank}" if chosen else "  –"
            ctk.CTkLabel(row, text=label, width=34, text_color=ACCENT if chosen else MUTED,
                         font=("Segoe UI", 15, "bold")).pack(side="left")
            info = (f"{format_time(moment.start)}–{format_time(moment.end)}  "
                    f"({moment.duration:.0f}s)  ·  heat {moment.heat / top_heat:.0%}")
            text = ctk.CTkFrame(row, fg_color="transparent")
            text.pack(side="left", fill="x", expand=True, padx=6, pady=6)
            ctk.CTkLabel(text, text=info, text_color=MUTED, font=("Segoe UI", 11),
                         anchor="w").pack(anchor="w")
            if chosen:
                entry = ctk.CTkEntry(text, height=30, placeholder_text="Caption for this clip")
                entry.pack(fill="x")
                entry.insert(0, moment.caption)
                self.auto_caption_entries[id(moment)] = (moment, entry)
            self.button(row, "Preview", lambda i=index: self.auto_preview(i),
                        secondary=True, width=78, height=30).pack(side="right", padx=8)

        self._auto_side(side)
        actions = ctk.CTkFrame(panel, fg_color="transparent")
        actions.pack(fill="x", padx=24, pady=(6, 22))
        self.button(actions, "Render Short", self.auto_render, width=160).pack(side="left", padx=(0, 10))
        self.button(actions, "Rewrite captions with AI", self.auto_rewrite,
                    secondary=True, width=210).pack(side="left")

    def _auto_side(self, side):
        project = self.auto_project
        moment = project.candidates[min(self.auto_focus, len(project.candidates) - 1)]
        ctk.CTkLabel(side, text="PREVIEW", text_color=MUTED,
                     font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        image = self._auto_frame(moment)
        holder = ctk.CTkLabel(side, text="" if image else "No preview", image=image,
                              text_color=MUTED, height=200)
        holder.pack(padx=14)
        holder.image = image
        ctk.CTkLabel(side, text=f"{format_time(moment.start)} – {format_time(moment.end)}",
                     text_color=ACCENT, font=("Segoe UI", 12, "bold")).pack(pady=(8, 2))
        self.button(side, "▶  Play clip", lambda: self.auto_play(moment),
                    secondary=True, width=140, height=32).pack(pady=(2, 8))
        ctk.CTkLabel(side, text=(moment.text(320) or "No transcript yet.") + "…",
                     text_color=MUTED, font=("Segoe UI", 11), wraplength=300,
                     justify="left").pack(anchor="w", padx=14, pady=(0, 14))

    # ------------------------------------------------------------ helpers
    def _auto_frame(self, moment):
        if not moment.file:
            return None
        path = PREVIEW_DIRECTORY / f"auto_{moment.file.stem}_{moment.start:.0f}.jpg"
        try:
            if not path.exists():
                at = max(0.0, moment.start - moment.file_offset) + moment.duration / 2
                self.workflow.capture_preview(moment.file, at, path)
            with Image.open(path) as img:
                img = img.copy()
            width = 300
            return ctk.CTkImage(light_image=img, dark_image=img,
                                size=(width, int(width * img.height / max(1, img.width))))
        except Exception:
            return None

    def _auto_sync(self):
        """Keep typed title and captions when the page is rebuilt."""
        project = self.auto_project
        if not project:
            return
        if getattr(self, "auto_title_entry", None) and self.auto_title_entry.winfo_exists():
            project.title = self.auto_title_entry.get().strip()
        for moment, entry in getattr(self, "auto_caption_entries", {}).values():
            if entry.winfo_exists():
                moment.caption = entry.get().strip()
        if getattr(self, "auto_key_entry", None) and self.auto_key_entry.winfo_exists():
            self.auto_key = self.auto_key_entry.get().strip()
        if getattr(self, "auto_url_entry", None) and self.auto_url_entry.winfo_exists():
            self.auto_url = self.auto_url_entry.get().strip()

    def auto_toggle(self, moment, chosen):
        self._auto_sync()
        project = self.auto_project
        if chosen and moment not in project.selected:
            if len(project.selected) >= 5:
                messagebox.showinfo("Five clips", "Untick a clip first. A Short uses exactly five.")
            else:
                project.selected.append(moment)
        elif not chosen and moment in project.selected:
            project.selected.remove(moment)
        self.workflow.rank_selected(project)
        self.show_page("Auto Top 5")

    def auto_preview(self, index):
        self._auto_sync()
        self.auto_focus = index
        self.show_page("Auto Top 5")

    def auto_play(self, moment):
        if moment.file:
            at = max(0.0, moment.start - moment.file_offset) + moment.duration / 2
            self.workflow.play_preview(moment.file, at, moment.duration)

    # ------------------------------------------------------------ jobs
    def auto_find(self):
        self._auto_sync()
        url = self.auto_url
        if not url:
            messagebox.showinfo("YouTube link", "Paste a YouTube link, or select a video on Discover.")
            return
        if not self.auto_rights_var.get():
            messagebox.showwarning("Usage rights", "Confirm that you may reuse the footage.")
            return
        key = self.auto_key or None
        self.start_job("Finding the most replayed moments...",
                       lambda log: self.workflow.auto_prepare(url, log, api_key=key),
                       self.auto_found, on_error=self.auto_failed)

    def auto_failed(self, message, error):
        if isinstance(error, NoHeatmapError):
            messagebox.showinfo("Video skipped", message)
            return True
        return False

    def auto_found(self, project):
        self.auto_project = project
        self.auto_focus = 0
        self.show_page("Auto Top 5")

    def auto_rewrite(self):
        self._auto_sync()
        project = self.auto_project
        if len(project.selected) != 5:
            messagebox.showinfo("Five clips", "Tick exactly five clips first.")
            return
        key = self.auto_key or None
        self.start_job("Rewriting the title and captions...",
                       lambda log: self.workflow.write_captions(project, log, api_key=key),
                       lambda _: self.show_page("Auto Top 5"))

    def auto_render(self):
        self._auto_sync()
        project = self.auto_project
        if len(project.selected) != 5:
            messagebox.showinfo("Five clips", "Tick exactly five clips first.")
            return
        if not project.title or not all(m.caption for m in project.selected):
            messagebox.showinfo("Missing text", "Add a title and a caption for every clip.")
            return
        self.start_job("Rendering your Short...",
                       lambda log: self.workflow.auto_render(project, log),
                       self.auto_rendered)

    def auto_rendered(self, path):
        self.exported_video = path
        self.render_folder = path.parent
        self.upload_title = self.auto_project.title
        messagebox.showinfo("Render completed", f"Saved {path.name} in\n{path.parent}")
        self.show_page("Auto Top 5")

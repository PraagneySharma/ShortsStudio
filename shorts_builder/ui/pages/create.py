"""Top 5 compilation screen, adapting the legacy video compiler."""
from pathlib import Path
from datetime import datetime
from tkinter import filedialog, messagebox
import customtkinter as ctk
from ...config import OUTPUT_DIRECTORY
from ..theme import TEXT, MUTED, ACCENT

class CreatePage:
    def create_page(self):
        panel = self.panel("Create a Top 5 Short",
                           "Uses your existing video compiler: numbering, ranking overlays and captions.")
        ctk.CTkLabel(panel, text="CLIP FOLDER", text_color=MUTED,
                     font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=24)
        row = ctk.CTkFrame(panel, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(5, 15))
        name = str(self.clips_folder) if self.clips_folder else "No clips selected"
        ctk.CTkLabel(row, text=name[-105:], text_color=TEXT,
                     font=("Segoe UI", 12), anchor="w").pack(side="left", fill="x", expand=True)
        self.button(row, "Browse clips", self.choose_clips,
                    secondary=True, width=134).pack(side="right")
        count = len(list(self.clips_folder.glob("*.mp4"))) if self.clips_folder else 0
        ctk.CTkLabel(panel, text=f"{count} clips available  •  {count//5} compilations possible",
                     text_color=ACCENT, font=("Segoe UI", 14, "bold")).pack(
                         anchor="w", padx=24, pady=(0, 18))
        if self.clips_folder:
            for item in sorted(self.clips_folder.glob("*.mp4"))[:8]:
                ctk.CTkLabel(panel, text="  " + item.name, text_color=MUTED,
                             font=("Segoe UI", 12), anchor="w").pack(anchor="w", padx=24)
        self.button(panel, "Generate Top 5", self.generate,
                    width=175).pack(anchor="w", padx=24, pady=24)

        panel = self.panel("Output", "Your finished file stays on your computer until you explicitly upload it.")
        ctk.CTkLabel(panel, text=str(self.exported_video) if self.exported_video else
                     "No rendered video yet.", text_color=TEXT, font=("Segoe UI", 12),
                     wraplength=750).pack(anchor="w", padx=24, pady=(0, 14))
        self.button(panel, "Go to publishing", lambda: self.show_page("Publish"),
                    secondary=True, width=195).pack(anchor="w", padx=24, pady=(0, 24))

    def choose_clips(self):
        directory = filedialog.askdirectory(title="Choose folder with MP4 clips")
        if directory:
            self.clips_folder = Path(directory)
            self.show_page("Create")

    def generate(self):
        if not self.clips_folder:
            messagebox.showinfo("Missing clips", "Choose a folder first.")
            return
        output = OUTPUT_DIRECTORY / ("render_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
        self.start_job("Running the original Top 5 renderer...",
                       lambda log: self.workflow.render(self.clips_folder, output, log),
                       self.render_done)

    def render_done(self, paths):
        self.render_folder = paths[0].parent if paths else None
        self.exported_video = paths[0] if paths else None
        if not paths:
            messagebox.showwarning("No output", "Renderer did not produce an MP4.")
        else:
            messagebox.showinfo("Render completed", f"Created {len(paths)} video(s).")
            self.show_page("Publish")

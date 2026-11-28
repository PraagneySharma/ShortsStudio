"""Public video discovery and source selection screen."""
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk
from ...config import SOURCE_DIRECTORY
from ...processing.media import format_time
from ..theme import SIDE, TEXT, MUTED, ACCENT, ACCENT_HOVER

class DiscoverPage:
    def discover_page(self):
        panel = self.panel("Find footage", "Search public YouTube videos by subject. No more manually browsing multiple tabs.")
        row = ctk.CTkFrame(panel, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(0, 15))
        entry = self._input(row, "e.g. Trevor Wallace funniest moments", 580)
        entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        entry.insert(0, self.query_text)
        entry.bind("<Return>", lambda _: self.search(entry.get()))
        self.button(row, "Find videos", lambda: self.search(entry.get()), width=138).pack(side="left")
        examples = ctk.CTkFrame(panel, fg_color="transparent")
        examples.pack(fill="x", padx=24, pady=(0, 20))
        ctk.CTkLabel(examples, text="IDEAS", font=("Segoe UI", 11, "bold"),
                     text_color=MUTED).pack(side="left", padx=(0, 10))
        for term in ["Sidemen Among Us", "Shane Gillis", "Trevor Wallace"]:
            self.button(examples, term, lambda t=term: self.search(t + " best moments"),
                        secondary=True, height=34, width=137).pack(side="left", padx=4)

        if self.results:
            result_panel = self.panel(f"Search results  /  {len(self.results)}",
                                      "Choose a source to download. Use only material you have rights or permission to reuse.")
            for item in self.results:
                cell = ctk.CTkFrame(result_panel, fg_color=SIDE, corner_radius=9)
                cell.pack(fill="x", padx=18, pady=4)
                text_frame = ctk.CTkFrame(cell, fg_color="transparent")
                text_frame.pack(side="left", fill="both", expand=True, padx=13, pady=10)
                ctk.CTkLabel(text_frame, text=item["title"][:90],
                             font=("Segoe UI", 13, "bold"), text_color=TEXT,
                             anchor="w").pack(anchor="w")
                details = item["channel"]
                if isinstance(item.get("duration"), (float, int)):
                    details += f"    •    {format_time(item['duration'])}"
                ctk.CTkLabel(text_frame, text=details, text_color=MUTED,
                             font=("Segoe UI", 11)).pack(anchor="w")
                self.button(cell, "Select", lambda video=item: self.choose_video(video),
                            secondary=True, width=90).pack(side="right", padx=12)

        panel = self.panel("Selected source", "You can also import a local MP4 without downloading from YouTube.")
        name = self.selected_video["title"] if self.selected_video else "No video selected"
        ctk.CTkLabel(panel, text=name[:100], text_color=TEXT,
                     font=("Segoe UI", 13), anchor="w", wraplength=690).pack(
                         fill="x", padx=24, pady=(0, 10))
        self.rights_var = tk.BooleanVar(value=self.rights_confirmed)
        ctk.CTkCheckBox(
            panel, text="I confirm I have permission or rights to reuse this source footage.",
            variable=self.rights_var, command=lambda: setattr(
                self, "rights_confirmed", bool(self.rights_var.get())),
            text_color=MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER).pack(
                anchor="w", padx=24, pady=(0, 15))
        actions = ctk.CTkFrame(panel, fg_color="transparent")
        actions.pack(fill="x", padx=24, pady=(0, 22))
        self.button(actions, "Download selected", self.download_selected, width=190).pack(side="left", padx=(0, 8))
        self.button(actions, "Use local video", self.open_local_video,
                    secondary=True, width=160).pack(side="left")
        self.button(actions, "Top 5 from most replayed", self.auto_from_selected,
                    secondary=True, width=210).pack(side="left", padx=(8, 0))

    def auto_from_selected(self):
        if not self.selected_video:
            messagebox.showinfo("Select source", "Select a search result first.")
            return
        self.auto_url = self.selected_video["url"]
        self.rights_confirmed = bool(self.rights_var.get())
        self.show_page("Auto Top 5")

    def search(self, query):
        self.query_text = query.strip()
        if not self.query_text:
            messagebox.showinfo("Search", "Enter a search phrase.")
            return
        self.start_job("Searching YouTube titles and channels...",
                       lambda log: self.workflow.search(self.query_text),
                       lambda results: self.search_complete(results))

    def search_complete(self, results):
        self.results = results
        self.show_page("Discover")
        if not results:
            messagebox.showinfo("No results", "No matches found. Try a different phrase.")

    def choose_video(self, video):
        self.selected_video = video
        self.rights_confirmed = False
        self.show_page("Discover")

    def download_selected(self):
        if not self.selected_video:
            messagebox.showinfo("Select source", "Select a search result first.")
            return
        if not self.rights_var.get():
            messagebox.showwarning("Usage rights", "Confirm that you may reuse the footage.")
            return
        url = self.selected_video["url"]
        folder = SOURCE_DIRECTORY
        self.start_job("Downloading the selected video...",
                       lambda log: self.workflow.download(url, folder, progress=log),
                       self.download_done)

    def download_done(self, path):
        self.source_file = Path(path)
        self.duration = 0
        self.boundaries = []
        self.candidates = []
        self.show_page("Review")

    def open_local_video(self):
        # Default to the same folder used by YouTube downloads, whether the
        # picker is opened from Discover or Review. Users can browse elsewhere.
        SOURCE_DIRECTORY.mkdir(parents=True, exist_ok=True)
        path = filedialog.askopenfilename(
            title="Choose video",
            initialdir=str(SOURCE_DIRECTORY),
            filetypes=[
                ("Videos", "*.mp4 *.mkv *.mov *.webm"), ("All files", "*.*")])
        if path:
            self.source_file = Path(path)
            self.duration = 0
            self.boundaries = []
            self.candidates = []
            self.show_page("Review")

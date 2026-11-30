"""User-reviewed YouTube publishing screen."""
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk
from ...config import OUTPUT_DIRECTORY
from ...services.publishing import PRIVATE_DIRECTORY
from ..theme import BG, SUBTLE, TEXT, MUTED, ACCENT, ACCENT_HOVER, BORDER

class PublishPage:
    def publish_page(self):
        panel = self.panel("Upload to YouTube", "Official YouTube API, browser authorization, and a deliberate upload confirmation.")
        ctk.CTkLabel(panel, text="VIDEO FILE", font=("Segoe UI", 10, "bold"),
                     text_color=MUTED).pack(anchor="w", padx=24)
        row = ctk.CTkFrame(panel, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(5, 17))
        ctk.CTkLabel(row, text=str(self.exported_video)[-100:] if self.exported_video else
                     "No video selected", text_color=TEXT, font=("Segoe UI", 12),
                     anchor="w").pack(side="left", fill="x", expand=True)
        self.button(row, "Select MP4", self.select_upload_file,
                    secondary=True, width=122).pack(side="right")

        ctk.CTkLabel(panel, text="TITLE", font=("Segoe UI", 10, "bold"),
                     text_color=MUTED).pack(anchor="w", padx=24)
        title = self._input(panel, "Your short title")
        title.pack(fill="x", padx=24, pady=(5, 15))
        title.insert(0, self.upload_title or self.topic)
        self.title_input = title
        ctk.CTkLabel(panel, text="DESCRIPTION", font=("Segoe UI", 10, "bold"),
                     text_color=MUTED).pack(anchor="w", padx=24)
        self.description_input = ctk.CTkTextbox(panel, fg_color=BG,
                                                border_width=1, border_color=BORDER,
                                                height=110, text_color=TEXT)
        self.description_input.pack(fill="x", padx=24, pady=(5, 14))
        self.description_input.insert("1.0", self.description)
        row = ctk.CTkFrame(panel, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(0, 15))
        self.privacy_var = tk.StringVar(value=self.privacy)
        ctk.CTkLabel(row, text="VISIBILITY", text_color=MUTED,
                     font=("Segoe UI", 11, "bold")).pack(side="left", padx=(0, 14))
        ctk.CTkOptionMenu(row, variable=self.privacy_var,
                          values=["private", "unlisted", "public"],
                          fg_color=SUBTLE, button_color=BORDER,
                          button_hover_color=ACCENT_HOVER,
                          text_color=TEXT).pack(side="left")
        self.kids_var = tk.BooleanVar(value=self.made_for_kids)
        ctk.CTkCheckBox(row, text="Made for kids", variable=self.kids_var,
                        text_color=MUTED, fg_color=ACCENT,
                        hover_color=ACCENT_HOVER).pack(side="left", padx=22)
        ctk.CTkLabel(panel, text="GOOGLE OAUTH DESKTOP CONFIGURATION", text_color=MUTED,
                     font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=24)
        row = ctk.CTkFrame(panel, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(4, 17))
        ctk.CTkLabel(row, text=Path(self.client_file).name if self.client_file else
                     "Choose the client configuration from Google Cloud",
                     text_color=MUTED, font=("Segoe UI", 12)).pack(side="left", fill="x", expand=True)
        self.button(row, "Browse JSON", self.choose_client,
                    secondary=True, width=135).pack(side="right")
        self.publish_confirm = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            panel, variable=self.publish_confirm,
            text="I have the rights to publish this content and confirm the audience setting.",
            text_color=MUTED, fg_color=ACCENT,
            hover_color=ACCENT_HOVER).pack(anchor="w", padx=24, pady=(3, 16))
        self.button(panel, "Upload to YouTube", self.upload,
                    width=200).pack(anchor="w", padx=24, pady=(0, 24))

    def select_upload_file(self):
        start = (Path(self.exported_video).parent if self.exported_video
                 else OUTPUT_DIRECTORY)
        filename = filedialog.askopenfilename(filetypes=[("MP4 videos", "*.mp4")],
                                              initialdir=str(start) if Path(start).is_dir() else None)
        if filename:
            self.exported_video = Path(filename)
            self.show_page("Publish")

    def choose_client(self):
        path = filedialog.askopenfilename(
            filetypes=[("JSON files", "*.json")],
            initialdir=str(PRIVATE_DIRECTORY) if PRIVATE_DIRECTORY.is_dir() else None)
        if path:
            self.client_file = path
            self.show_page("Publish")

    def upload(self):
        if not self.exported_video:
            messagebox.showwarning("Video missing", "Select an exported MP4.")
            return
        if not self.client_file:
            messagebox.showwarning("Authorization needed", "Choose your Google OAuth Desktop JSON.")
            return
        if not self.publish_confirm.get():
            messagebox.showwarning("Review required", "Confirm rights and audience before uploading.")
            return
        self.upload_title = self.title_input.get().strip()
        self.description = self.description_input.get("1.0", "end").strip()
        self.privacy = self.privacy_var.get()
        self.made_for_kids = bool(self.kids_var.get())
        prompt = f"Upload '{self.upload_title}' to your channel as {self.privacy}?"
        if not messagebox.askyesno("Confirm YouTube upload", prompt):
            return
        self.start_job("Authorizing and uploading...",
                       lambda log: self.workflow.publish(
                           self.exported_video, self.upload_title,
                           self.description, self.client_file,
                           self.privacy, self.made_for_kids, log),
                       self.upload_done)

    def upload_done(self, url):
        self.activity.configure(text="Upload completed: " + url)
        messagebox.showinfo("YouTube upload completed", url)

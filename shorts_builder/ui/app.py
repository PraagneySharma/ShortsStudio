"""Application shell: layout, navigation and asynchronous job execution."""
from __future__ import annotations
from queue import Empty, Queue
import threading
import sys
from tkinter import messagebox
try:
    import customtkinter as ctk
except ImportError as error:
    raise SystemExit("Install UI packages: py -3.13 -m pip install -r requirements-studio.txt") from error
from ..config import ROOT, DATA_ROOT
from ..models import Progress
from ..workflows.pipeline import StudioWorkflow
from .theme import BG, SIDE, PANEL, SUBTLE, TEXT, MUTED, ACCENT, ACCENT_HOVER, BORDER, WHITE
from .pages.discover import DiscoverPage
from .pages.auto import AutoPage
from .pages.review import ReviewPage
from .pages.create import CreatePage
from .pages.publish import PublishPage

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

class Studio(DiscoverPage, AutoPage, ReviewPage, CreatePage, PublishPage, ctk.CTk):
    STEPS = [
        ("Discover", "Find and save source videos"),
        ("Auto Top 5", "Most replayed parts to a Short"),
        ("Review", "Detect and refine cuts"),
        ("Create", "Make your Top 5 video"),
        ("Publish", "Send to your channel"),
    ]


    def __init__(self):
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "ShortsStudio.YouTubeShortsBuilder")
            except (AttributeError, OSError):
                pass
        super().__init__(fg_color=BG)
        self.workflow = StudioWorkflow(DATA_ROOT)
        self.title("Shorts Studio")
        if sys.platform == "win32":
            icon = ROOT / "assets" / "shorts_studio.ico"
            if icon.is_file():
                try:
                    self.iconbitmap(default=str(icon))
                except Exception:
                    pass
        self.geometry("1220x820")
        self.minsize(960, 690)
        self.page = "Discover"
        self.events = Queue()
        self.busy = False
        self.success_callback = None
        self.results = []
        self.selected_video = None
        self.source_file = None
        self.duration = 0.0
        self.boundaries = []
        self.candidates = []
        self.detection_mode = "Smart"
        self.whisper_model = "small"
        self.use_cloud_review = False
        self.playhead = 0.0
        self.preview_image = None
        self.clips_folder = None
        self.render_folder = None
        self.exported_video = None
        self.query_text = ""
        self.topic = "Top 5 Funniest Moments"
        # The OAuth client the daily autopilot already uses, so Publish needs no browsing.
        from ..services.publishing import DEFAULT_CLIENT_FILE
        self.client_file = str(DEFAULT_CLIENT_FILE) if DEFAULT_CLIENT_FILE.is_file() else ""
        self.upload_title = ""
        self.description = ""
        self.privacy = "private"
        self.made_for_kids = False
        self.rights_confirmed = False
        self.nav_buttons = {}

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        sidebar = ctk.CTkFrame(self, width=240, fg_color=SIDE, corner_radius=0)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        ctk.CTkLabel(sidebar, text="SHORTS", text_color=TEXT,
                     font=("Segoe UI", 26, "bold")).pack(anchor="w", padx=25, pady=(32, 0))
        ctk.CTkLabel(sidebar, text="STUDIO    /    v2", text_color=ACCENT,
                     font=("Segoe UI", 13, "bold")).pack(anchor="w", padx=25, pady=(0, 32))
        for index, (title, detail) in enumerate(self.STEPS, start=1):
            btn = ctk.CTkButton(
                sidebar, text=f"  {index:02d}    {title}", height=50, anchor="w",
                corner_radius=9, fg_color="transparent", hover_color=SUBTLE,
                text_color=MUTED, font=("Segoe UI", 15, "bold"),
                command=lambda name=title: self.show_page(name))
            btn.pack(fill="x", padx=14, pady=3)
            self.nav_buttons[title] = btn
        ctk.CTkLabel(sidebar, text="WORKFLOW", text_color=MUTED,
                     font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=26, pady=(35, 10))
        ctk.CTkLabel(sidebar,
            text="Search  →  Auto Top 5  →  Upload\n\nor manual: Review  →  Create",
            text_color=MUTED, justify="left", wraplength=190,
            font=("Segoe UI", 12)).pack(anchor="w", padx=26)
        ctk.CTkLabel(sidebar, text="Source rights and final upload\nremain under your control.",
                     text_color=MUTED, font=("Segoe UI", 11),
                     justify="left").pack(side="bottom", anchor="w", padx=26, pady=25)

        self.content = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(1, weight=1)
        top = ctk.CTkFrame(self.content, fg_color=BG)
        top.grid(row=0, column=0, sticky="ew", padx=32, pady=(22, 0))
        top.grid_columnconfigure(0, weight=1)
        self.title_label = ctk.CTkLabel(top, text="", font=("Segoe UI", 28, "bold"),
                                        text_color=TEXT)
        self.title_label.grid(row=0, column=0, sticky="w")
        self.status_label = ctk.CTkLabel(top, text="Ready", text_color=ACCENT,
                                         font=("Segoe UI", 12))
        self.status_label.grid(row=0, column=1, sticky="e")
        self.progress = ctk.CTkProgressBar(top, height=3, mode="indeterminate",
                                           progress_color=ACCENT, fg_color=SUBTLE)
        self.progress.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.progress.set(0)
        self.progress.grid_remove()
        self.surface = ctk.CTkScrollableFrame(
            self.content, fg_color=BG, scrollbar_button_color=SUBTLE)
        self.surface.grid(row=1, column=0, sticky="nsew", padx=26, pady=(15, 12))
        self.surface.grid_columnconfigure(0, weight=1)
        bottom = ctk.CTkFrame(self.content, fg_color=SIDE, corner_radius=0, height=72)
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.grid_columnconfigure(0, weight=1)
        self.activity = ctk.CTkLabel(bottom, text="No jobs running.",
                                     text_color=MUTED, font=("Segoe UI", 12),
                                     anchor="w", wraplength=760)
        self.activity.grid(row=0, column=0, padx=28, pady=19, sticky="w")
        self.show_page("Discover")
        self.after(100, self.poll_events)

    def _heading(self, parent, title, subtitle):
        ctk.CTkLabel(parent, text=title, text_color=TEXT,
                     font=("Segoe UI", 21, "bold"), anchor="w").pack(
                         anchor="w", padx=24, pady=(21, 4))
        ctk.CTkLabel(parent, text=subtitle, text_color=MUTED,
                     font=("Segoe UI", 12), anchor="w",
                     wraplength=720).pack(anchor="w", padx=24, pady=(0, 17))

    def panel(self, title, subtitle):
        panel = ctk.CTkFrame(self.surface, fg_color=PANEL, corner_radius=14,
                             border_width=1, border_color=BORDER)
        panel.pack(fill="x", padx=4, pady=10)
        self._heading(panel, title, subtitle)
        return panel

    def button(self, parent, text, command, secondary=False, **kwargs):
        kwargs.setdefault('height', 40)
        return ctk.CTkButton(parent, text=text, command=command,
                             fg_color=SUBTLE if secondary else ACCENT,
                             hover_color=BORDER if secondary else ACCENT_HOVER,
                             text_color=TEXT if secondary else WHITE,
                             corner_radius=9, font=("Segoe UI", 13, "bold"), **kwargs)

    def _input(self, parent, placeholder="", width=460):
        return ctk.CTkEntry(parent, placeholder_text=placeholder, width=width,
                            height=42, fg_color=BG, border_color=BORDER,
                            text_color=TEXT)

    def show_page(self, name):
        # Preserve a partially written draft when switching steps or browsing files.
        if self.page == "Publish" and hasattr(self, "title_input") and self.title_input.winfo_exists():
            self.upload_title = self.title_input.get()
            self.description = self.description_input.get("1.0", "end").strip()
            self.privacy = self.privacy_var.get()
            self.made_for_kids = bool(self.kids_var.get())
        if self.page == "Auto Top 5":
            self._auto_sync()
        self.page = name
        for title, button in self.nav_buttons.items():
            chosen = title == name
            button.configure(fg_color=SUBTLE if chosen else "transparent",
                             text_color=ACCENT if chosen else MUTED)
        self.title_label.configure(text=name)
        for child in self.surface.winfo_children():
            child.destroy()
        {"Discover": self.discover_page, "Auto Top 5": self.auto_page,
         "Review": self.review_page,
         "Create": self.create_page, "Publish": self.publish_page}[name]()

    def start_job(self, message, worker, callback, on_error=None):
        if self.busy:
            messagebox.showinfo("Job in progress", "Complete the running job first.")
            return
        self.busy = True
        self.success_callback = callback
        self.error_callback = on_error
        self.status_label.configure(text="Working")
        self.activity.configure(text=message)
        self.progress.configure(mode="indeterminate")
        self.progress.grid()
        self.progress.start()
        def background():
            try:
                result = worker(lambda detail: self.events.put(("log", detail)))
                self.events.put(("done", result))
            except Exception as exc:
                self.events.put(("failed", exc))
        threading.Thread(target=background, daemon=True).start()

    def poll_events(self):
        try:
            while True:
                kind, detail = self.events.get_nowait()
                if kind == "log":
                    if isinstance(detail, Progress):
                        if self.progress.cget("mode") != "determinate":
                            self.progress.stop()
                            self.progress.configure(mode="determinate")
                        self.progress.set(max(0.0, min(1.0, detail.fraction)))
                        self.status_label.configure(
                            text=f"{round(max(0.0, min(1.0, detail.fraction)) * 100)}%")
                    self.activity.configure(text=str(detail))
                elif kind in {"done", "failed"}:
                    self.busy = False
                    self.progress.stop()
                    self.progress.grid_remove()
                    self.status_label.configure(text="Ready" if kind == "done" else "Error")
                    if kind == "failed":
                        self.activity.configure(text=str(detail))
                        handler = getattr(self, "error_callback", None)
                        if not (handler and handler(str(detail), detail)):
                            messagebox.showerror("Operation failed", str(detail))
                    else:
                        self.activity.configure(text="Completed successfully.")
                        if self.success_callback:
                            self.success_callback(detail)
        except Empty:
            pass
        self.after(100, self.poll_events)


def main():
    Studio().mainloop()

"""Tkinter GUI of the P2P messaging platform (UDP multicast discovery).

Run:                python main.py
Two peers on ONE computer (for a demo):
    python main.py --sip-port 50002 --rtp-port 50001
    python main.py --sip-port 50012 --rtp-port 50011

All network work happens in controller.py.  Events from background threads are
queued and executed on the Tk thread by _poll(), because Tkinter is not
thread-safe.
"""

import argparse
import queue
import re
import time
import tkinter as tk
from tkinter import messagebox

import database
from config import SIP_PORT, CHAT_PORT
from controller import P2PController

# --- WhatsApp-like palette -------------------------------------------------
GREEN_DARK = "#008069"       # header bars
GREEN = "#25D366"            # accents / presence dot
BG = "#f0f2f5"               # application background
CHAT_BG = "#efeae2"          # conversation wallpaper
BUBBLE_ME = "#d9fdd3"        # my messages
BUBBLE_PEER = "#ffffff"      # peer messages
TEXT = "#111b21"
MUTED = "#667781"
RED = "#cf222e"
ROW_SELECTED = "#e9edef"
AVATAR_COLORS = ["#25a3a3", "#6a5acd", "#d9534f", "#e08e0b", "#3b82f6",
                 "#8e44ad", "#16a085", "#c2185b"]
FONT = "Arial"
RTL_PATTERN = re.compile(r"[\u0590-\u08FF]")


class GuiEvents:
    """Receives controller events (any thread) and queues them for Tk."""

    def __init__(self, ui_queue):
        self._queue = ui_queue

    def __getattr__(self, name):
        def push(*args):
            self._queue.put((name, args))
        return push


class ScrollFrame:
    """A vertically scrollable area (canvas + inner frame)."""

    def __init__(self, parent, bg):
        self.outer = tk.Frame(parent, bg=bg)
        self.canvas = tk.Canvas(self.outer, bg=bg, highlightthickness=0)
        self.scrollbar = tk.Scrollbar(self.outer, orient="vertical",
                                      command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.inner = tk.Frame(self.canvas, bg=bg)
        self.window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(
            self.window, width=e.width))

        def wheel(event):
            if getattr(event, "num", 0) == 4 or getattr(event, "delta", 0) > 0:
                self.canvas.yview_scroll(-1, "units")
            else:
                self.canvas.yview_scroll(1, "units")

        def enter(_event):
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.canvas.bind_all(sequence, wheel)

        def leave(_event):
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.canvas.unbind_all(sequence)

        self.canvas.bind("<Enter>", enter)
        self.canvas.bind("<Leave>", leave)

    def pack(self, **options):
        self.outer.pack(**options)

    def clear(self):
        for child in self.inner.winfo_children():
            child.destroy()

    def scroll_to_end(self):
        self.canvas.update_idletasks()
        self.canvas.yview_moveto(1.0)


class App:

    def __init__(self, sip_port=SIP_PORT, rtp_port=CHAT_PORT):
        self.sip_port = sip_port
        self.rtp_port = rtp_port

        self.root = tk.Tk()
        self.root.title("P2P Messaging")
        self.root.geometry("420x660")
        self.root.minsize(380, 560)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close_application)

        self.ui_queue = queue.Queue()
        self.controller = None
        self.email = None

        self.peer_rows = []                 # peers currently listed
        self.selected_peer_id = None
        self.peers_area = None
        self.status = None
        self.discovery_button = None

        self.calling_dialog = None
        self.calling_label = None
        self.incoming_dialog = None

        self.chat_window = None
        self.chat_area = None
        self.chat_entry = None
        self.chat_history = []              # (sender, text) of the current session

        self.show_login()
        self.root.after(50, self._poll)

    def run(self):
        self.root.mainloop()

    # ------------------------------------------------------------------
    # event pump
    # ------------------------------------------------------------------

    def _poll(self):
        try:
            while True:
                name, args = self.ui_queue.get_nowait()
                handler = getattr(self, "on_" + name, None)
                if handler:
                    try:
                        handler(*args)
                    except Exception as error:
                        print(f"GUI handler on_{name} failed:", error)
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    # ------------------------------------------------------------------
    # widget helpers
    # ------------------------------------------------------------------

    def clear(self):
        for widget in self.root.winfo_children():
            if isinstance(widget, tk.Toplevel):
                continue
            widget.destroy()

    def label(self, parent, text, size=11, bold=False, color=TEXT, bg=None, **options):
        return tk.Label(parent, text=text, fg=color, bg=bg or parent["bg"],
                        font=(FONT, size, "bold" if bold else "normal"), **options)

    def button(self, parent, text, command, color=GREEN_DARK, width=18, fg="white"):
        return tk.Button(parent, text=text, command=command, bg=color, fg=fg,
                         activebackground=color, activeforeground=fg,
                         relief="flat", bd=0, width=width, pady=7,
                         font=(FONT, 10, "bold"), cursor="hand2")

    def header_bar(self, parent, title, subtitle=""):
        bar = tk.Frame(parent, bg=GREEN_DARK)
        bar.pack(fill="x")
        self.label(bar, title, 16, True, "white", GREEN_DARK).pack(
            anchor="w", padx=16, pady=(14, 0 if subtitle else 14))
        if subtitle:
            self.label(bar, subtitle, 9, False, "#d1f4ea", GREEN_DARK).pack(
                anchor="w", padx=16, pady=(0, 12))
        return bar

    def avatar(self, parent, email, size=44, bg=None):
        """Round avatar with the initial of the e-mail address."""
        canvas = tk.Canvas(parent, width=size, height=size, highlightthickness=0,
                           bg=bg or parent["bg"])
        color = AVATAR_COLORS[sum(map(ord, email)) % len(AVATAR_COLORS)]
        canvas.create_oval(1, 1, size - 1, size - 1, fill=color, outline=color)
        canvas.create_text(size / 2, size / 2, text=email[:1].upper(),
                           fill="white", font=(FONT, int(size * 0.4), "bold"))
        return canvas

    def card_entry(self, parent, text, secret=False):
        self.label(parent, text, 9, False, MUTED).pack(anchor="w", pady=(14, 2))
        entry = tk.Entry(parent, show="*" if secret else "", relief="flat",
                         font=(FONT, 11), bg="#f0f2f5", fg=TEXT,
                         insertbackground=TEXT)
        entry.pack(fill="x", ipady=8)
        return entry

    # ------------------------------------------------------------------
    # login / register
    # ------------------------------------------------------------------

    def show_login(self):
        self.clear()
        self.header_bar(self.root, "P2P Messaging", "SIP-like signalling · RTP · UDP multicast")

        card = tk.Frame(self.root, bg="white")
        card.pack(fill="x", padx=24, pady=36, ipadx=18, ipady=18)
        inner = tk.Frame(card, bg="white")
        inner.pack(fill="x", padx=20, pady=14)
        self.label(inner, "Welcome", 18, True, TEXT).pack(anchor="w")
        self.label(inner, "Sign in to see who is online", 10, False, MUTED).pack(anchor="w")

        email = self.card_entry(inner, "Email")
        password = self.card_entry(inner, "Password", secret=True)

        def do_login(event=None):
            self.login(email.get(), password.get())

        password.bind("<Return>", do_login)
        self.button(inner, "Login", do_login, width=20).pack(fill="x", pady=(22, 8))
        self.button(inner, "Create account", self.show_register,
                    "#e9edef", fg=GREEN_DARK).pack(fill="x")
        email.focus_set()

    def show_register(self):
        self.clear()
        self.header_bar(self.root, "Create account", "Your e-mail is your identity on the network")

        card = tk.Frame(self.root, bg="white")
        card.pack(fill="x", padx=24, pady=28)
        inner = tk.Frame(card, bg="white")
        inner.pack(fill="x", padx=20, pady=14)

        email = self.card_entry(inner, "Email")
        password = self.card_entry(inner, "Password (min. 8 characters)", secret=True)
        confirm = self.card_entry(inner, "Confirm password", secret=True)

        def do_register():
            if password.get() != confirm.get():
                messagebox.showerror("Registration", "Passwords do not match.")
                return
            ok, message = database.register_user(email.get(), password.get())
            if ok:
                messagebox.showinfo("Registration", message)
                self.show_login()
            else:
                messagebox.showerror("Registration", message)

        self.button(inner, "Register", do_register, width=20).pack(fill="x", pady=(22, 8))
        self.button(inner, "Back", self.show_login, "#e9edef", fg=GREEN_DARK).pack(fill="x")

    def login(self, email, password):
        email = email.strip().lower()
        if not email or not password:
            messagebox.showerror("Login", "Enter your email and password.")
            return
        if not database.login_user(email, password):
            messagebox.showerror("Login", "Invalid email or password.")
            return
        self.email = email
        self.show_home()

    # ------------------------------------------------------------------
    # home: discovery + peers ("contacts")
    # ------------------------------------------------------------------

    def show_home(self):
        self.controller = P2PController(self.email, GuiEvents(self.ui_queue),
                                        self.sip_port, self.rtp_port)
        try:
            self.controller.start(with_discovery=False)
        except OSError as error:
            self.controller = None
            messagebox.showerror(
                "SIP port",
                f"Cannot listen on UDP port {self.sip_port}: {error}\n\n"
                "Is another instance running? Start this one with --sip-port.")
            self.show_login()
            return

        self.clear()
        self.peer_rows = []
        self.selected_peer_id = None

        bar = self.header_bar(self.root, "Chats", f"Logged in as {self.email}")
        self.status = self.label(bar, "", 9, False, "#d1f4ea", GREEN_DARK)
        self.status.pack(anchor="w", padx=16, pady=(0, 10))

        self.peers_area = ScrollFrame(self.root, "white")
        self.peers_area.pack(fill="both", expand=True)

        bottom = tk.Frame(self.root, bg=BG)
        bottom.pack(fill="x", padx=14, pady=12)
        self.button(bottom, "Connect", self.connect_selected, GREEN_DARK, 10).pack(
            side="left", expand=True, fill="x", padx=(0, 6))
        self.discovery_button = self.button(bottom, "Stop discovery",
                                            self.toggle_discovery, "#e9edef", 14, GREEN_DARK)
        self.discovery_button.pack(side="left", expand=True, fill="x", padx=3)
        self.button(bottom, "Logout", self.logout, "#e9edef", 8, RED).pack(
            side="left", expand=True, fill="x", padx=(6, 0))

        self.render_peers()
        self.start_discovery()

    def start_discovery(self):
        try:
            self.controller.start_discovery()
        except RuntimeError as error:
            messagebox.showwarning("Discovery", str(error))
            self.on_discovery_status(False)

    def toggle_discovery(self):
        if self.controller.discovery:
            self.controller.stop_discovery()
        else:
            self.start_discovery()

    def on_discovery_status(self, running):
        if self.status is None or not self.status.winfo_exists():
            return
        if running:
            self.status.config(text="● Discovery running (UDP multicast)")
            self.discovery_button.config(text="Stop discovery")
        else:
            self.status.config(text="○ Discovery stopped")
            self.discovery_button.config(text="Start discovery")

    def on_peers_changed(self, peers):
        if self.peers_area is None:
            return
        self.peer_rows = peers
        if self.selected_peer_id not in [p["peer_id"] for p in peers]:
            self.selected_peer_id = None
        self.render_peers()

    def render_peers(self):
        self.peers_area.clear()
        if not self.peer_rows:
            self.label(self.peers_area.inner,
                       "Nobody is online yet.\nPeers on your network appear here automatically.",
                       10, False, MUTED, "white", justify="center").pack(pady=60)
            return

        for peer in self.peer_rows:
            selected = peer["peer_id"] == self.selected_peer_id
            background = ROW_SELECTED if selected else "white"

            row = tk.Frame(self.peers_area.inner, bg=background, cursor="hand2")
            row.pack(fill="x")
            self.avatar(row, peer["email"], 46, background).pack(
                side="left", padx=(14, 12), pady=10)

            text = tk.Frame(row, bg=background)
            text.pack(side="left", fill="x", expand=True)
            self.label(text, peer["email"], 11, True, TEXT, background).pack(anchor="w")
            self.label(text, f"● online · {peer['ip']}:{peer['sip_port']}", 9,
                       False, GREEN_DARK, background).pack(anchor="w")

            tk.Frame(self.peers_area.inner, bg="#e9edef", height=1).pack(fill="x", padx=(72, 0))

            for widget in (row, text):
                widget.bind("<Button-1>", lambda e, p=peer: self.select_peer(p))
                widget.bind("<Double-Button-1>", lambda e, p=peer: self.select_peer(p, True))
            for child in list(row.winfo_children()) + list(text.winfo_children()):
                child.bind("<Button-1>", lambda e, p=peer: self.select_peer(p))
                child.bind("<Double-Button-1>", lambda e, p=peer: self.select_peer(p, True))

    def select_peer(self, peer, connect=False):
        self.selected_peer_id = peer["peer_id"]
        self.render_peers()
        if connect:
            self.connect_selected()

    def connect_selected(self):
        peer = next((p for p in self.peer_rows
                     if p["peer_id"] == self.selected_peer_id), None)
        if peer is None:
            messagebox.showwarning("Connect", "Select a peer first.")
            return
        error = self.controller.connect(peer)
        if error:
            messagebox.showwarning("Connect", error)
            return
        self.show_calling_dialog(peer)

    # ------------------------------------------------------------------
    # calling / incoming dialogs
    # ------------------------------------------------------------------

    def _dialog(self, title, peer_email, subtitle):
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.geometry("340x250")
        dialog.configure(bg="white")
        dialog.transient(self.root)
        self.avatar(dialog, peer_email, 76, "white").pack(pady=(24, 8))
        self.label(dialog, peer_email, 12, True, TEXT, "white").pack()
        label = self.label(dialog, subtitle, 10, False, MUTED, "white")
        label.pack(pady=(2, 14))
        return dialog, label

    def show_calling_dialog(self, peer):
        self.close_calling_dialog()
        dialog, label = self._dialog("Calling", peer["email"], "Calling ...")
        self.button(dialog, "Cancel", self.cancel_call, RED, 14).pack()
        dialog.protocol("WM_DELETE_WINDOW", self.cancel_call)
        self.calling_dialog, self.calling_label = dialog, label

    def close_calling_dialog(self):
        if self.calling_dialog is not None:
            self.calling_dialog.destroy()
            self.calling_dialog = None

    def cancel_call(self):
        self.controller.cancel_call()          # SIP CANCEL
        self.close_calling_dialog()

    def on_ringing(self):
        if self.calling_dialog is not None and self.calling_label is not None:
            self.calling_label.config(text="Ringing ...")

    def on_call_failed(self, message):
        self.close_calling_dialog()
        messagebox.showwarning("Call failed", message)

    def on_incoming_call(self, info, respond):
        self.close_incoming_dialog()
        dialog, _label = self._dialog("Incoming chat", info["email"],
                                      f"wants to chat with you · {info['ip']}")

        def answer(accept):
            self.close_incoming_dialog()
            respond(accept)

        row = tk.Frame(dialog, bg="white")
        row.pack()
        self.button(row, "Decline", lambda: answer(False), RED, 11).pack(side="left", padx=6)
        self.button(row, "Accept", lambda: answer(True), GREEN_DARK, 11).pack(side="left", padx=6)
        dialog.protocol("WM_DELETE_WINDOW", lambda: answer(False))
        self.incoming_dialog = dialog

    def close_incoming_dialog(self):
        if self.incoming_dialog is not None:
            self.incoming_dialog.destroy()
            self.incoming_dialog = None

    def on_incoming_closed(self):
        if self.incoming_dialog is not None:
            self.close_incoming_dialog()
            messagebox.showinfo("Incoming call", "The call was cancelled or not answered in time.")

    # ------------------------------------------------------------------
    # chat window (bubbles)
    # ------------------------------------------------------------------

    def on_chat_started(self, peer):
        self.close_calling_dialog()
        self.close_incoming_dialog()
        self.close_chat_window()
        self.chat_history = []

        window = tk.Toplevel(self.root)
        window.title(f"Chat with {peer['email']}")
        window.geometry("420x660")
        window.minsize(360, 480)
        window.configure(bg=CHAT_BG)
        window.protocol("WM_DELETE_WINDOW", self.end_chat)     # the X button hangs up

        bar = tk.Frame(window, bg=GREEN_DARK)
        bar.pack(fill="x")
        self.avatar(bar, peer["email"], 40, GREEN_DARK).pack(side="left", padx=(12, 10), pady=10)
        info = tk.Frame(bar, bg=GREEN_DARK)
        info.pack(side="left")
        self.label(info, peer["email"], 11, True, "white", GREEN_DARK).pack(anchor="w")
        self.label(info, "online · RTP/UDP · UTF-8 text", 8, False, "#d1f4ea", GREEN_DARK).pack(anchor="w")
        tk.Button(bar, text="End", command=self.end_chat, bg=RED, fg="white",
                  activebackground=RED, activeforeground="white", relief="flat",
                  bd=0, padx=14, pady=4, font=(FONT, 9, "bold"),
                  cursor="hand2").pack(side="right", padx=12)

        area = ScrollFrame(window, CHAT_BG)

        bottom = tk.Frame(window, bg=BG)
        bottom.pack(side="bottom", fill="x")
        field = tk.Frame(bottom, bg="white")
        field.pack(side="left", fill="x", expand=True, padx=(10, 6), pady=10)
        entry = tk.Entry(field, relief="flat", font=(FONT, 11), bg="white", fg=TEXT,
                         insertbackground=TEXT)
        entry.pack(fill="x", padx=12, ipady=9)
        entry.bind("<Return>", lambda e: self.send_message())
        tk.Button(bottom, text="➤", command=self.send_message, bg=GREEN_DARK,
                  fg="white", activebackground=GREEN_DARK, activeforeground="white",
                  relief="flat", bd=0, width=4, pady=6, font=(FONT, 12, "bold"),
                  cursor="hand2").pack(side="right", padx=(0, 10), pady=10)

        area.pack(fill="both", expand=True)
        entry.focus_set()

        self.chat_window, self.chat_area, self.chat_entry = window, area, entry
        self.system_note("Session established · messages are sent as RTP over UDP")

    def close_chat_window(self):
        if self.chat_window is not None:
            self.chat_window.destroy()
        self.chat_window = self.chat_area = self.chat_entry = None

    def system_note(self, text):
        if self.chat_area is None:
            return
        row = tk.Frame(self.chat_area.inner, bg=CHAT_BG)
        row.pack(fill="x", pady=8)
        tk.Label(row, text=text, bg="#fff3c4", fg="#54656f", font=(FONT, 8),
                 padx=10, pady=3).pack()
        self.chat_area.scroll_to_end()

    def append_chat(self, sender, message):
        self.chat_history.append((sender, message))
        if self.chat_area is None:
            return

        mine = sender == "You"
        stamp = time.strftime("%H:%M")
        rtl = bool(RTL_PATTERN.search(message))

        row = tk.Frame(self.chat_area.inner, bg=CHAT_BG)
        row.pack(fill="x", padx=10, pady=2)
        bubble = tk.Frame(row, bg=BUBBLE_ME if mine else BUBBLE_PEER)
        bubble.pack(anchor="e" if mine else "w", padx=(48, 0) if mine else (0, 48))

        tk.Label(bubble, text=message, bg=bubble["bg"], fg=TEXT, font=(FONT, 11),
                 wraplength=250, justify="right" if rtl else "left",
                 anchor="e" if rtl else "w").pack(fill="x", padx=10, pady=(6, 0))
        tk.Label(bubble, text=stamp + ("  ✓" if mine else ""), bg=bubble["bg"],
                 fg=MUTED, font=(FONT, 7)).pack(anchor="e", padx=10, pady=(0, 4))
        self.chat_area.scroll_to_end()

    def send_message(self):
        if self.chat_entry is None:
            return
        message = self.chat_entry.get().strip()
        if not message:
            return
        ok, reason = self.controller.send_message(message)
        if not ok:
            messagebox.showwarning("Message not sent", reason)
            return
        self.append_chat("You", message)
        self.chat_entry.delete(0, tk.END)

    def on_chat_message(self, sender, text):
        self.append_chat(sender, text)

    def end_chat(self):
        self.controller.end_call()             # SIP BYE
        self.close_chat_window()

    def on_chat_ended(self, reason):
        self.close_chat_window()
        messagebox.showinfo("Session ended", reason)

    def on_error(self, message):
        messagebox.showerror("Error", message)

    # ------------------------------------------------------------------
    # logout / quit
    # ------------------------------------------------------------------

    def _shutdown_controller(self):
        self.close_chat_window()
        self.close_calling_dialog()
        self.close_incoming_dialog()
        if self.controller:
            self.controller.stop()             # BYE + stop services
            self.controller = None

    def logout(self):
        self._shutdown_controller()
        self.email = None
        self.peer_rows = []
        self.peers_area = None
        self.show_login()

    def close_application(self):
        self._shutdown_controller()
        self.root.destroy()


def parse_args():
    parser = argparse.ArgumentParser(description="P2P messaging (UDP multicast)")
    parser.add_argument("--sip-port", type=int, default=SIP_PORT,
                        help=f"local UDP port for SIP signalling (default {SIP_PORT})")
    parser.add_argument("--rtp-port", type=int, default=CHAT_PORT,
                        help=f"local UDP port for RTP text (default {CHAT_PORT})")
    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_args()
    App(arguments.sip_port, arguments.rtp_port).run()

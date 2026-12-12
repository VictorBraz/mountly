"""Shown at startup when rclone or fuse3 is missing or too old: what is wrong and what to run."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from arch_drive.core.constants import MIN_RCLONE  # noqa: E402
from arch_drive.core.deps import format_version  # noqa: E402
from arch_drive.gui.controller import DependencyStatus  # noqa: E402


class DependencyPage(Gtk.ScrolledWindow):
    """Dismissable. Commands are copied to the clipboard; Arch Drive never runs them."""

    def __init__(self, host, status: DependencyStatus, on_check_again, on_dismiss):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.host = host
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24, margin_start=12, margin_end=12)
        self.set_child(Adw.Clamp(maximum_size=560, tightening_threshold=420, child=col))

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.CENTER)
        header.append(Gtk.Image(icon_name="dialog-warning-symbolic", pixel_size=48))
        title = Gtk.Label(label="Something Is Missing")
        title.add_css_class("title-2")
        blurb = Gtk.Label(
            label=f"Arch Drive needs rclone {format_version(MIN_RCLONE)} or newer and fuse3 to mount Google Drive.",
            wrap=True, justify=Gtk.Justification.CENTER,
        )
        blurb.add_css_class("dim-label")
        header.append(title)
        header.append(blurb)
        col.append(header)

        problems = Adw.PreferencesGroup(title="What Is Wrong")
        for text in status.problems:
            row = Adw.ActionRow(title_lines=0)
            row.set_use_markup(False)
            row.set_title(text)
            row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
            problems.add(row)
        col.append(problems)

        if status.steps:
            fixes = Adw.PreferencesGroup(
                title="How to Fix It",
                description="Run these in a terminal, then press Check Again. Arch Drive never runs them for you.",
            )
            for step in status.steps:
                fixes.add(self._step_row(step))
            col.append(fixes)

        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self.check_btn = Gtk.Button(label="Check Again")
        self.check_btn.add_css_class("suggested-action")
        self.check_btn.add_css_class("pill")
        self.check_btn.connect("clicked", lambda b: (b.set_sensitive(False), on_check_again()))
        skip = Gtk.Button(label="Continue Anyway")
        skip.add_css_class("pill")
        skip.connect("clicked", lambda *_: on_dismiss())
        buttons.append(self.check_btn)
        buttons.append(skip)
        col.append(buttons)

    def _step_row(self, step) -> Adw.ActionRow:
        subtitle = "\n".join(part for part in (step.command, step.note) if part)
        row = Adw.ActionRow(title_lines=0, subtitle_lines=0)
        row.set_use_markup(False)  # before the text is set: commands contain & and |
        row.set_title(step.title)
        row.set_subtitle(subtitle)
        row.set_subtitle_selectable(True)
        if step.command:
            copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Copy command")
            copy.add_css_class("flat")
            copy.update_property([Gtk.AccessibleProperty.LABEL], [f"Copy command: {step.title}"])
            copy.connect("clicked", lambda *_: self._copy(step.command))
            row.add_suffix(copy)
        return row

    def _copy(self, command: str) -> None:
        self.get_display().get_clipboard().set(command)
        self.host.toast("Command copied.")

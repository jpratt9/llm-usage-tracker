#!/usr/bin/env python3
"""LLM usage in the menu bar.

The icon is a pie of the session window of the CLI the next pass opens on: the
share of it used, filled clockwise from twelve o'clock. Clicking it opens a menu
of every CLI, in the order passes fall back through them, the one passes open on
ticked, each with a pie of its own and its session and weekly windows as the
share used and when they reset. With every CLI spent the pie is full, since the
next pass waits. With nothing to show, a reading that failed, it is a faint ring.

"Show in the menu bar", at the foot of the menu, changes which CLI the icon is
the pie of: the one the next pass opens on, as it is by default, or any one CLI
whatever passes do. The choice is kept in settings.json beside this file.

The numbers are read here, by usage.py: Claude's login and each alias account's
off the Keychain and the endpoint /usage asks, Codex's off the rollout files it
writes and Gemini's off agy's /usage. They are kept in usage.SHARED, which
clear_backlog.py reads usage through too, so the menu and its page match and
cost one reading between them. Nothing here needs clear_backlog.py running.
Under Codex's windows is the day's Codex pictures, which Codex reports
nowhere: the pipelines that draw them count each one (codex_images.py), and
the row shows the count against its limit, starting again at local midnight.
Under Gemini's are agy's pictures of the last five hours, counted the same way
(agy_images.py), each dropping off five hours after it was drawn.

    python3 menubar.py

It runs as the launch agent com.john.llm-usage-tracker, apart from
clear_backlog.py, so either restarts without the other.
"""

import json
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Callable

from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSBezierPath, NSColor,
                    NSControlStateValueOn, NSFont, NSFontAttributeName, NSFontWeightMedium, NSFontWeightSemibold,
                    NSForegroundColorAttributeName, NSImage, NSImageView, NSInsetRect, NSLineBreakByTruncatingTail,
                    NSMakePoint, NSMakeRect, NSMenu, NSMenuItem, NSMidX, NSMidY, NSStatusBar, NSTextAlignmentLeft,
                    NSTextAlignmentRight, NSTextField, NSVariableStatusItemLength, NSView, NSWidth)
from Foundation import NSAttributedString, NSObject
from PyObjCTools import AppHelper

import agy_images
import codex_images
import codex_usage
import colab_usage
import fish_usage
import flow_usage
import gemini_usage
from usage import CLAUDE, CODEX, GEMINI, SHARED, Usage

HERE = Path(__file__).resolve().parent
APP_NAME = "AI Usage Tracker"
# Which CLI the icon is the pie of, as "Show in the menu bar" last set it.
SETTINGS = HERE / "settings.json"
# The icon's default: whichever CLI the next pass opens on.
AUTO = "auto"
# Usage moves slowly, and usage.py reads each CLI once a minute at most anyway.
# A refusal that said when to come back is followed up right then instead.
POLL_SECONDS = 30
# Points. The menu bar's own icons are about this big, and a menu row's a little smaller.
ICON_SIZE = 18
ROW_ICON_SIZE = 14
# Fixed menu width in points: tight enough for zero wasted right margin, wide enough for aligned 2-column metrics.
MENU_WIDTH = 320.0
RIGHT_PAD = 12.0
# A row's characters before it's cut short with its whole text as a tooltip, so one long error can't widen the menu
MAX_ROW = 80


def clock(at: float) -> str:
    """"11:40 AM": the wall-clock time of a Unix timestamp, or "Tue 2:00 AM"
    once it is a day or more away, or "Dec 23" once it is a week or more away."""
    delta = at - time.time()
    if delta >= 7 * 24 * 60 * 60:
        return time.strftime("%b %-d", time.localtime(at))
    return time.strftime("%a %-I:%M %p" if delta >= 24 * 60 * 60 else "%-I:%M %p", time.localtime(at))


def claude_login_name(base: str = "Claude", claude_json: Path | None = None) -> str:
    """'Claude · john@john-pratt.com' from ~/.claude.json, or plain 'Claude' if unreadable."""
    path = claude_json if claude_json is not None else (Path.home() / ".claude.json")
    try:
        email = (json.loads(path.read_text(encoding="utf-8")).get("oauthAccount") or {}).get("emailAddress")
    except (OSError, ValueError, AttributeError):
        email = None
    return f"{base} · {email}" if email else base


def engine_name(engine: str, usage: dict | None = None) -> str:
    """How a CLI is named in the menu (including email + box for Gemini slots)."""
    if usage and usage.get("name"):
        return str(usage["name"])
    slot = gemini_usage.SLOTS_BY_KEY.get(engine)
    if slot is not None:
        return slot.title
    if engine == CLAUDE:
        return "Claude"
    if engine == CODEX:
        return "Codex"
    if engine == GEMINI:
        return "Gemini"
    if engine.startswith("codex-"):
        return f"Codex {engine.removeprefix('codex-')}"
    if engine.startswith("gemini-"):
        return f"Gemini {engine.removeprefix('gemini-')}"
    return engine


def engines(report: dict) -> list[tuple[str, dict]]:
    """Every tracked CLI with its usage, in menu order: Claude, Codex (+ Codex 2..), then Gemini (+ Gemini 2..)."""
    found: list[tuple[str, dict | None]] = [(CLAUDE, report.get("claude")), (CODEX, report.get("codex"))]
    for item in report.get("codex_extra") or []:
        found.append((item["key"], item))
    found.append((GEMINI, report.get("gemini")))
    for item in report.get("gemini_extra") or []:
        found.append((item["key"], item))
    return [(engine, usage) for engine, usage in found if usage]


def active_engine(report: dict) -> str | None:
    """Which tracked CLI is active in `report`, or None while every CLI is spent."""
    tracked = dict(engines(report))
    chosen = report.get("engine")
    if chosen is None or chosen in tracked:
        return chosen
    for engine, usage in tracked.items():
        if usage.get("ok") and usage.get("windows"):
            return engine
    return next(iter(tracked), None)


class ExtraAccounts:
    """Cached reader for secondary Codex (~/.codex-images-2+) and remote-box Gemini slots (e.g. pratt-solutions)."""

    def __init__(
        self,
        *,
        codex_homes: Callable[[], list[tuple[str, str, Path]]] = codex_usage.extra_codex_homes,
        gemini_slots: Callable[[], list[gemini_usage.GeminiSlot]] = gemini_usage.extra_gemini_slots,
        read_codex: Callable[[Path], list[dict]] = codex_usage.read_limits,
        read_remote_gemini: Callable[[gemini_usage.GeminiSlot], list[dict]] = (
            lambda slot: gemini_usage.read_remote_limits(
                slot.ssh_host, slot.remote_agy_bin, cache_path=slot.remote_cache_path
            )
        ),
        read_primary_credits: Callable[[], int | None] = gemini_usage.read_credits,
        read_remote_credits: Callable[[gemini_usage.GeminiSlot], int | None] = (
            lambda slot: gemini_usage.read_remote_credits(
                slot.ssh_host, slot.remote_agy_bin, cache_path=slot.remote_cache_path
            )
        ),
        ttl_seconds: float = 300.0,
    ) -> None:
        self._codex_homes = codex_homes
        self._gemini_slots = gemini_slots
        self._read_codex = read_codex
        self._read_remote_gemini = read_remote_gemini
        self._read_primary_credits = read_primary_credits
        self._read_remote_credits = read_remote_credits
        self._ttl = ttl_seconds
        self._cache: dict[str, dict] = {}
        self._credits_cache: dict[str, tuple[float, int | None]] = {}

    def _cached_credits(self, key: str, reader: Callable[[], int | None]) -> int | None:
        now = time.time()
        cached = self._credits_cache.get(key)
        if cached is not None and (now - cached[0]) < self._ttl:
            return cached[1]
        try:
            val = reader()
        except Exception:  # noqa: BLE001
            val = cached[1] if cached is not None else None
        self._credits_cache[key] = (now, val)
        return val

    def primary_credits(self) -> int | None:
        return self._cached_credits("gemini", self._read_primary_credits)

    def remote_codex_images(self) -> dict[str, int]:
        """The day's Codex pictures by login drawn on JohnsThinkpad, read at most once a ttl."""
        return self._cached_credits("codex-images-remote", codex_images.remote_today) or {}

    def _read_one(
        self,
        key: str,
        name: str,
        target,
        reader: Callable,
        *,
        meta: dict | None = None,
    ) -> dict:
        now = time.time()
        prev = self._cache.get(key)
        if prev is not None and prev.get("tried_at") is not None and (now - prev["tried_at"]) < self._ttl:
            return prev
        extra_meta = meta or {}
        try:
            windows = reader(target)
            entry = {
                "key": key,
                "name": name,
                **extra_meta,
                "ok": True,
                "error": None,
                "checked_at": now,
                "tried_at": now,
                "windows": windows,
                "back_at": None,
            }
        except Exception as exc:  # noqa: BLE001
            err = str(exc) or type(exc).__name__
            if prev is not None and prev.get("ok"):
                entry = {**prev, **extra_meta, "name": name, "error": err, "tried_at": now}
            else:
                entry = {
                    "key": key,
                    "name": name,
                    **extra_meta,
                    "ok": False,
                    "error": err,
                    "checked_at": None,
                    "tried_at": now,
                    "windows": [],
                    "back_at": None,
                }
        self._cache[key] = entry
        return entry

    def _read_gemini_slot(self, slot: gemini_usage.GeminiSlot) -> dict:
        meta = {"email": slot.email, "boxes": slot.boxes}
        if slot.paused_reason or not slot.ssh_host:
            return {
                "key": slot.key,
                "name": slot.title,
                **meta,
                "ok": False,
                "error": slot.paused_reason or "Not assigned to a box",
                "checked_at": None,
                "tried_at": None,
                "windows": [],
                "back_at": None,
            }
        entry = self._read_one(slot.key, slot.title, slot, self._read_remote_gemini, meta=meta)
        if entry.get("ok"):
            credits = self._cached_credits(slot.key, lambda: self._read_remote_credits(slot))
            if credits is not None:
                entry = {**entry, "ai_credits": credits}
        return entry

    def read(self) -> tuple[list[dict], list[dict]]:
        codex_list = [
            self._read_one(
                key,
                name,
                home,
                self._read_codex,
                meta={"folder": home.name, "plan": codex_usage.account_plan(home)},
            )
            for key, name, home in self._codex_homes()
        ]
        gemini_list = [self._read_gemini_slot(slot) for slot in self._gemini_slots()]
        return codex_list, gemini_list


def read_codex_gemini(usage: Usage, extra: ExtraAccounts | None = None) -> dict:
    """Read Claude, Codex, and Gemini usage (including remote-box Gemini slots)."""
    claude = {**usage.claude(), "name": claude_login_name(), "back_at": usage.back_at(CLAUDE)}
    codex = {**usage.codex(), "back_at": usage.back_at(CODEX), "folder": codex_usage.CODEX_HOME.name,
             "plan": codex_usage.account_plan(codex_usage.CODEX_HOME),
             "name": codex_usage.login_name("Codex", codex_usage.CODEX_HOME)}
    primary_slot = gemini_usage.PRIMARY_GEMINI_SLOT
    gemini = {
        **usage.gemini(),
        "name": primary_slot.title,
        "email": primary_slot.email,
        "boxes": primary_slot.boxes,
        "back_at": usage.back_at(GEMINI),
    }
    chain = (CLAUDE, CODEX, GEMINI)
    active = next((e for e in chain if usage.takes_passes(e)), None)
    if active is None:
        active = next((e for e in chain if usage.unreadable(e) and not usage.is_claude_out(e)), None)
    report: dict = {"engine": active, "fallback_at": usage.fallback_at, "claude": claude, "codex": codex, "gemini": gemini}
    if extra is not None:
        p_credits = extra.primary_credits()
        if p_credits is not None:
            gemini["ai_credits"] = p_credits
        report["codex_images_remote"] = extra.remote_codex_images()
        codex_extra, gemini_extra = extra.read()
        if codex_extra:
            report["codex_extra"] = codex_extra
        if gemini_extra:
            report["gemini_extra"] = gemini_extra
    return report


def session(usage: dict) -> dict | None:
    """The window a CLI's pie shows: its weekly window (`seven_day` / label 'Weekly'), falling back to its first
    window where it has no weekly one. None while nothing has been read."""
    windows = usage["windows"]
    return next((window for window in windows if window["key"] == "seven_day" or window.get("label") == "Weekly"),
                windows[0] if windows else None)


def share(usage: dict | None) -> float | None:
    """How much of a CLI's pie is filled, 0 to 1, or None with nothing read to fill it."""
    window = session(usage) if usage else None
    return None if window is None else min(max(window["used"], 0), 100) / 100


def shown_in(report: dict, shown: str) -> str:
    """Which the icon is the pie of: `shown`, or AUTO where that CLI isn't in
    the answer any more (an alias taken out of ~/.zshrc)."""
    return shown if shown in dict(engines(report)) else AUTO


def icon_share(report: dict | None, shown: str = AUTO) -> float | None:
    """How much of the menu bar's pie is filled: the session window of the CLI
    `shown`, or by default of the CLI the next pass opens on, which is full
    while every CLI is spent, since the next pass waits. None while usage
    can't be read or that CLI's reading failed."""
    if report is None:
        return None
    usages = dict(engines(report))
    if shown_in(report, shown) != AUTO:
        return share(usages[shown])
    active = active_engine(report)
    if active is None:
        return 1.0
    return share(usages.get(active))


def load_shown(path: Path = SETTINGS) -> str:
    """The CLI the icon was last set to show, or AUTO where it never was."""
    try:
        shown = json.loads(path.read_text(encoding="utf-8")).get("shown")
    except (OSError, ValueError, AttributeError):
        return AUTO
    return shown if isinstance(shown, str) else AUTO


def save_shown(shown: str, path: Path = SETTINGS) -> None:
    path.write_text(json.dumps({"shown": shown}), encoding="utf-8")


def _compact_count(value: int) -> str:
    """Format exact thousands compactly (`25000` -> `25k`, `250000` -> `250k`), else comma-formatted."""
    if value >= 1000 and value % 1000 == 0:
        return f"{value // 1000}k"
    return f"{value:,}"


def _compact_dollars(value: float) -> str:
    if abs(value - round(value)) < 0.005 and value >= 1:
        return f"${int(round(value))}"
    return f"${value:.2f}"


def window_line(window: dict) -> str:
    """"Session 8% (4:00 PM)": compact window share used and reset time."""
    resets = f" ({clock(window['resets_at'])})" if window["resets_at"] is not None else ""
    return f"{window['label']} {window['used']:.0f}%{resets}"


def why(usage: dict) -> str:
    """Why a CLI's windows are missing or old: the reason its reading failed and,
    while the last good windows stand in, when those were read."""
    if not usage["ok"]:
        return usage["error"]
    return f"Last read {clock(usage['checked_at'])} and not refreshing: {usage['error']}"


def pie(filled: float | None, size: float) -> NSImage:
    """A ring around a pie `filled` of the way round, 0 to 1, clockwise from
    twelve o'clock; the ring alone, faint, for None. A template image, so the
    menu bar tints it for light and dark like its own icons."""

    def draw(rect) -> bool:
        ring = NSBezierPath.bezierPathWithOvalInRect_(NSInsetRect(rect, 1, 1))
        ring.setLineWidth_(1.5)
        NSColor.colorWithWhite_alpha_(0, 0.35 if filled is None else 1).setStroke()
        ring.stroke()
        if filled:
            disc = NSInsetRect(rect, 3.5, 3.5)
            if filled >= 1:
                # An arc from twelve round to twelve again is no arc at all.
                wedge = NSBezierPath.bezierPathWithOvalInRect_(disc)
            else:
                center = NSMakePoint(NSMidX(disc), NSMidY(disc))
                wedge = NSBezierPath.bezierPath()
                wedge.moveToPoint_(center)
                wedge.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(
                    center, NSWidth(disc) / 2, 90, 90 - 360 * filled, True)
                wedge.closePath()
            NSColor.blackColor().setFill()
            wedge.fill()
        return True

    image = NSImage.imageWithSize_flipped_drawingHandler_((size, size), False, draw)
    image.setTemplate_(True)
    return image


def _label(text: str, frame: tuple[float, float, float, float], font, color,
           align=NSTextAlignmentLeft) -> NSTextField:
    field = NSTextField.labelWithString_(text)
    field.setFrame_(NSMakeRect(*frame))
    field.setFont_(font)
    field.setTextColor_(color)
    field.setAlignment_(align)
    field.setLineBreakMode_(NSLineBreakByTruncatingTail)
    return field


def _split_header(title: str) -> tuple[str, str, str]:
    """Split 'Gemini 1 · billpratt99@gmail.com (Mac)' -> ('Gemini 1', 'billpratt99@gmail.com', 'Mac')."""
    badge = ""
    rest = title.strip()
    if rest.endswith(")") and " (" in rest:
        head, tail = rest.rsplit(" (", 1)
        badge = tail[:-1].strip()
        rest = head.strip()
    if " · " in rest:
        primary, subtitle = rest.split(" · ", 1)
        return primary.strip(), subtitle.strip(), badge
    return rest, "", badge


def _value_color(used_pct: float | None):
    if used_pct is not None:
        if used_pct >= 100.0:
            return NSColor.systemRedColor()
        if used_pct >= 85.0:
            return NSColor.systemOrangeColor()
    return NSColor.labelColor()


def _header_view(title: str, icon: NSImage, *, active: bool = False, top_gap: float = 0.0) -> NSView:
    height = 23.0 + top_gap
    view = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, MENU_WIDTH, height))
    y = 3.0
    if active:
        view.addSubview_(_label(
            "✓", (9.0, y + 0.5, 13.0, 16.0),
            NSFont.systemFontOfSize_weight_(11.5, NSFontWeightSemibold),
            NSColor.labelColor(),
        ))
    iv = NSImageView.alloc().initWithFrame_(NSMakeRect(24.0, y + 1.5, ROW_ICON_SIZE, ROW_ICON_SIZE))
    iv.setImage_(icon)
    view.addSubview_(iv)

    primary, subtitle, badge = _split_header(title)
    badge_w = 0.0
    if badge:
        badge_font = NSFont.systemFontOfSize_(11.0)
        measured = NSAttributedString.alloc().initWithString_attributes_(
            badge, {NSFontAttributeName: badge_font}
        ).size().width
        badge_w = min(72.0, measured + 4.0)
        view.addSubview_(_label(
            badge, (MENU_WIDTH - RIGHT_PAD - badge_w, y + 1.0, badge_w, 15.0),
            badge_font, NSColor.secondaryLabelColor(), align=NSTextAlignmentRight,
        ))

    text_right = MENU_WIDTH - RIGHT_PAD - (badge_w + 6.0 if badge else 0.0)
    primary_font = NSFont.systemFontOfSize_weight_(13.0, NSFontWeightSemibold)
    sub_font = NSFont.systemFontOfSize_(11.5)
    attr = NSAttributedString.alloc().initWithString_attributes_(
        primary, {NSFontAttributeName: primary_font, NSForegroundColorAttributeName: NSColor.labelColor()}
    )
    if subtitle:
        from Foundation import NSMutableAttributedString
        joined = NSMutableAttributedString.alloc().initWithAttributedString_(attr)
        joined.appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(
            f"  {subtitle}",
            {NSFontAttributeName: sub_font, NSForegroundColorAttributeName: NSColor.secondaryLabelColor()},
        ))
        attr = joined
    field = NSTextField.labelWithString_("")
    field.setFrame_(NSMakeRect(44.0, y, max(40.0, text_right - 44.0), 17.0))
    field.setAttributedStringValue_(attr)
    field.setLineBreakMode_(NSLineBreakByTruncatingTail)
    view.addSubview_(field)
    return view


def _metric_view(label: str, value: str, meta: str = "", *, used_pct: float | None = None) -> NSView:
    height = 19.0
    view = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, MENU_WIDTH, height))
    y = 2.0
    view.addSubview_(_label(
        label, (44.0, y, 58.0, 15.0),
        NSFont.systemFontOfSize_(12.0),
        NSColor.secondaryLabelColor(),
    ))
    meta_w = 106.0 if meta else 0.0
    val_w = (MENU_WIDTH - RIGHT_PAD - meta_w - (6.0 if meta else 0.0)) - 104.0
    view.addSubview_(_label(
        value, (104.0, y, max(60.0, val_w), 15.0),
        NSFont.monospacedDigitSystemFontOfSize_weight_(12.0, NSFontWeightMedium),
        _value_color(used_pct),
    ))
    if meta:
        view.addSubview_(_label(
            meta, (MENU_WIDTH - RIGHT_PAD - meta_w, y + 0.5, meta_w, 14.0),
            NSFont.systemFontOfSize_(11.0),
            NSColor.secondaryLabelColor(),
            align=NSTextAlignmentRight,
        ))
    return view


def _note_view(text: str, *, level: int = 1) -> NSView:
    height = 19.0
    view = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, MENU_WIDTH, height))
    x = 44.0 if level > 0 else 14.0
    view.addSubview_(_label(
        text, (x, 2.0, MENU_WIDTH - RIGHT_PAD - x, 15.0),
        NSFont.systemFontOfSize_(11.5),
        NSColor.secondaryLabelColor(),
    ))
    return view


def _attach_view(item: NSMenuItem, view: NSView) -> NSMenuItem:
    # AppKit still measures item.title()/attributedTitle() when sizing NSMenu even with setView_(),
    # which widened the menu past MENU_WIDTH (and pushed the submenu '>' caret right) whenever a
    # long error note_row was present. Keep item.title() intact for tests, but shrink its hidden
    # attributedTitle so only the custom NSView determines menu width.
    if item.title():
        item.setAttributedTitle_(NSAttributedString.alloc().initWithString_attributes_(
            item.title(), {NSFontAttributeName: NSFont.systemFontOfSize_(0.1)}
        ))
    item.setView_(view)
    return item


def header_row(title: str, icon: NSImage, *, active: bool = False, top_gap: float = 0.0) -> NSMenuItem:
    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
    item.setImage_(icon)
    if active:
        item.setState_(NSControlStateValueOn)
    return _attach_view(item, _header_view(title, icon, active=active, top_gap=top_gap))


def metric_row(label: str, value: str, meta: str = "", *, used_pct: float | None = None) -> NSMenuItem:
    plain = f"{label} {value}" + (f" ({meta})" if meta else "")
    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(plain, None, "")
    item.setIndentationLevel_(1)
    return _attach_view(item, _metric_view(label, value, meta, used_pct=used_pct))


def note_row(title: str, *, level: int = 1) -> NSMenuItem:
    item = row(title, level=level, enabled=False)
    return _attach_view(item, _note_view(item.title(), level=level))


def row(title: str, level: int = 0, enabled: bool = True) -> NSMenuItem:
    """A menu row to read, not choose. One that isn't enabled is greyed: a
    reason, where numbers should have been. One longer than MAX_ROW (a long
    error) is cut short on one line, its whole text the tooltip hovering it
    shows; it stays enabled so the hover reaches it, greyed by its colour."""
    shown = " ".join(title.split())
    if len(shown) <= MAX_ROW:
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
        item.setEnabled_(enabled)
    else:
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(shown[:MAX_ROW - 1].rstrip() + "…", None, "")
        item.setToolTip_(title)
        if not enabled:
            item.setAttributedTitle_(NSAttributedString.alloc().initWithString_attributes_(
                item.title(), {NSFontAttributeName: NSFont.menuFontOfSize_(0),
                               NSForegroundColorAttributeName: NSColor.disabledControlTextColor()}))
    item.setIndentationLevel_(level)
    return item


def choices(report: dict, shown: str, target) -> NSMenuItem:
    """The "Show in the menu bar" row: a submenu of what the icon can be the
    pie of, the CLI the next pass opens on and then each CLI, ticked on the
    one it is. Choosing one sends it to `target`'s choose:."""
    submenu = NSMenu.alloc().init()
    submenu.setAutoenablesItems_(False)
    shown = shown_in(report, shown)
    for key, title in [(AUTO, "The CLI the next pass opens on"),
                       *((engine, engine_name(engine, usage)) for engine, usage in engines(report))]:
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "choose:", "")
        item.setTarget_(target)
        item.setRepresentedObject_(key)
        if key == shown:
            item.setState_(NSControlStateValueOn)
        submenu.addItem_(item)
    item = row("Show in the menu bar")
    item.setSubmenu_(submenu)
    return item


def codex_pictures(report: dict | None) -> dict[str, dict]:
    """fill's `images`: each Codex login's day's pictures by its folder (.codex-images-2), the ones counted on this
    Mac plus the ones on JohnsThinkpad (the report's codex_images_remote)."""
    remote = (report or {}).get("codex_images_remote") or {}
    return {
        usage["folder"]: codex_images.today(
            account=usage["folder"],
            more=remote.get(usage["folder"], 0),
            plan=usage.get("plan"),
        )
        for _, usage in engines(report or {}) if usage.get("folder")
    }


def codex_images_metric(usage: dict, im: dict) -> tuple[str, str, str, float | None]:
    """Structured (label, value, meta, used_pct) for Codex's Images row.

    OpenAI ties ChatGPT/Codex image generation to the same weekly quota as Codex text (not a separate
    midnight pool), so when the weekly window is at 100%, images are capped at 0 left until that weekly
    reset. Below 100%, shows today's drawn count against the account's plan estimate (6,400 for Pro 20x,
    1,600 for Pro 5x) with 'shared w/ 7d'."""
    win = session(usage)
    cap_used = float(win["used"]) if win is not None else 0.0
    cap_resets = clock(win["resets_at"]) if (win is not None and win.get("resets_at") is not None) else ""
    count = int(im.get("count") or 0)
    limit = int(im.get("limit") or codex_images.LIMIT)
    if cap_used >= 100.0:
        val = f"0 left ({count:,})" if count > 0 else "0 left"
        return ("Images", val, cap_resets, 100.0)
    img_used = float(im.get("used") or 0.0)
    return ("Images", f"{count:,} / {limit:,}", "shared w/ 7d", max(cap_used, img_used))


def images_line(images: dict) -> str:
    """"Images 44/1,600 (12:00 AM)": compact day's Codex pictures (codex_images.today's)."""
    return f"Images {images['count']:,}/{images['limit']:,} ({clock(images['resets_at'])})"


def agy_images_line(images: dict) -> str:
    """"Images 44/666 (5h, 3:12 PM)": compact agy pictures of the last five hours."""
    frees = f", {clock(images['frees_at'])}" if images["frees_at"] is not None else ""
    return f"Images {images['count']:,}/{images['limit']:,} (5h{frees})"


def fish_share(account: dict) -> float | None:
    """How much of a Fish Audio account's pie is filled, 0 to 1, or None when nothing was read."""
    used = account.get("used")
    return None if used is None else min(max(used, 0.0), 100.0) / 100.0


def fish_metrics(account: dict) -> list[tuple[str, str, str, float | None]]:
    """Structured (label, value, right_meta, used_pct) rows for one Fish Audio account."""
    out: list[tuple[str, str, str, float | None]] = []
    avail = account.get("available_credit")
    top_up = account.get("cumulative_top_up")
    if avail is not None:
        val = f"${avail:.2f} / {_compact_dollars(top_up)}" if (top_up and top_up > 0) else f"${avail:.2f}"
        out.append(("API", val, "", None))
    bal, total = account.get("package_balance"), account.get("package_total")
    if bal is not None and total:
        plan = (account.get("package_type") or "Plan").capitalize()
        resets = clock(account["resets_at"]) if account.get("resets_at") is not None else ""
        pct = 100.0 * (1.0 - float(bal) / float(total)) if total > 0 else None
        out.append((plan, f"{_compact_count(int(bal))} / {_compact_count(int(total))}", resets, pct))
    return out


def fish_lines(account: dict) -> list[str]:
    return [f"{lbl} {val}" + (f" ({meta})" if meta else "") for lbl, val, meta, _ in fish_metrics(account)]


def flow_share(account: dict) -> float | None:
    """How much of a Google Flow account's monthly credit pie is filled, 0 to 1, or None."""
    used = account.get("used")
    return None if used is None else min(max(float(used), 0.0), 100.0) / 100.0


def flow_metric(account: dict) -> tuple[str, str, str, float | None] | None:
    """Structured (label, value, right_meta, used_pct) row for one Google Flow account."""
    credits_used = account.get("credits_used")
    limit = account.get("monthly_limit")
    if credits_used is None or limit is None:
        return None
    meta: list[str] = []
    pct_val: float | None = None
    if limit > 0:
        pct = account.get("used")
        if isinstance(pct, (int, float)):
            pct_val = float(pct)
            meta.append(f"{pct:.0f}%")
        val = f"{_compact_count(int(credits_used))} / {_compact_count(int(limit))}"
    else:
        val = _compact_count(int(credits_used))
    videos = int(account.get("videos") or 0)
    if videos > 0:
        meta.append(f"{videos:,}v")
    if account.get("resets_at") is not None:
        meta.append(clock(account["resets_at"]))
    return ("Flow", val, " · ".join(meta), pct_val)


def flow_lines(account: dict) -> list[str]:
    m = flow_metric(account)
    if m is None:
        return []
    lbl, val, meta, _ = m
    return [f"{lbl} {val}" + (f" ({meta})" if meta else "")]


def _engine_group(engine: str) -> str:
    if engine == CLAUDE or engine.startswith("claude"):
        return CLAUDE
    if engine == CODEX or engine.startswith("codex-"):
        return CODEX
    if engine == GEMINI or engine.startswith("gemini-"):
        return GEMINI
    return engine


def _flow_for_gemini(engine: str, usage: dict, flow: list[dict] | None) -> dict | None:
    """Find the Google Flow account belonging to a Gemini slot (matched by email, then slot index)."""
    if not flow or not (engine == GEMINI or engine.startswith("gemini-")):
        return None
    email = str(usage.get("email") or "").strip().lower()
    if not email:
        slot = gemini_usage.SLOTS_BY_KEY.get(engine)
        email = slot.email.strip().lower() if slot is not None else ""
    if email:
        for account in flow:
            if str(account.get("email") or "").strip().lower() == email:
                return account
    want_key = "flow-1" if engine == GEMINI else f"flow-{engine.removeprefix('gemini-')}"
    for account in flow:
        if account.get("key") == want_key:
            return account
    return None


def colab_metric(account: dict) -> tuple[str, str, str, float | None] | None:
    """Structured (label, value, right_meta, used_pct) row for one Google Colab account."""
    balance = account.get("balance")
    if balance is None:
        return None
    bal = float(balance)
    quota = account.get("monthly_quota")
    if quota is None:
        quota = colab_usage.DEFAULT_MONTHLY_QUOTA
    quota_f = float(quota)
    rem_pct = account.get("remaining_pct")
    if rem_pct is None and quota_f > 0:
        rem_pct = (bal / quota_f) * 100.0
    used_pct = account.get("used_pct")
    if used_pct is None and rem_pct is not None:
        used_pct = max(0.0, min(100.0, 100.0 - float(rem_pct)))
    val = f"{float(rem_pct):.0f}% left" if rem_pct is not None else f"{bal:,.0f} CU"
    active = int(account.get("active_runtimes") or 0)
    rate = float(account.get("rate_per_hr") or 0.0)
    if active > 0:
        gpu_word = "GPU" if active == 1 else "GPUs"
        meta = f"{active} {gpu_word} · {rate:.1f}/hr" if rate > 0 else f"{active} {gpu_word}"
    else:
        meta = "idle"
    return ("Colab", val, meta, float(used_pct) if used_pct is not None else None)


def _colab_for_gemini(engine: str, usage: dict, colab: list[dict] | None) -> dict | None:
    """Find the Google Colab account belonging to a Gemini slot (matched by email, then slot index)."""
    if not colab or not (engine == GEMINI or engine.startswith("gemini-")):
        return None
    email = str(usage.get("email") or "").strip().lower()
    if not email:
        slot = gemini_usage.SLOTS_BY_KEY.get(engine)
        email = slot.email.strip().lower() if slot is not None else ""
    if email:
        for account in colab:
            if str(account.get("email") or "").strip().lower() == email:
                return account
    want_key = "colab-1" if engine == GEMINI else f"colab-{engine.removeprefix('gemini-')}"
    for account in colab:
        if account.get("key") == want_key:
            return account
    return None


def fill(menu: NSMenu, report: dict | None, shown: str = AUTO, target=None, images: dict | None = None,
         gemini_images: dict | None = None, fish: list[dict] | None = None,
         flow: list[dict] | None = None, colab: list[dict] | None = None) -> NSMenu:
    """Build a fixed-width, 2-column scannable menu grouped by provider (Codex | Gemini+Flow | Fish Audio)."""
    menu.removeAllItems()
    if report is None:
        menu.addItem_(note_row("Couldn't read the usage windows: menubar.log says why", level=0))
        return menu
    active = active_engine(report)
    if active is None:
        menu.addItem_(note_row("Every CLI's usage is spent: the next pass waits", level=0))
        menu.addItem_(NSMenuItem.separatorItem())
    prev_group: str | None = None
    for engine, usage in engines(report):
        group = _engine_group(engine)
        same_group = prev_group == group
        if prev_group is not None and not same_group:
            menu.addItem_(NSMenuItem.separatorItem())
        prev_group = group

        menu.addItem_(header_row(
            engine_name(engine, usage),
            pie(share(usage), ROW_ICON_SIZE),
            active=(engine == active),
            top_gap=5.0 if same_group else 0.0,
        ))

        for window in usage["windows"]:
            resets = clock(window["resets_at"]) if window["resets_at"] is not None else ""
            label = "Text+Img" if (group == CODEX and window["label"] == "Weekly") else window["label"]
            menu.addItem_(metric_row(label, f"{window['used']:.0f}%", resets, used_pct=float(window["used"])))

        if usage.get("ai_credits") is not None:
            menu.addItem_(metric_row("Credits", f"{int(usage['ai_credits']):,}"))

        if images is not None and usage.get("folder") in images:
            lbl, val, meta, pct_val = codex_images_metric(usage, images[usage["folder"]])
            menu.addItem_(metric_row(lbl, val, meta, used_pct=pct_val))

        if usage["error"]:
            menu.addItem_(note_row(why(usage), level=1))

        if engine == GEMINI and gemini_images is not None:
            frees = f"5h · {clock(gemini_images['frees_at'])}" if gemini_images["frees_at"] is not None else "5h"
            menu.addItem_(metric_row(
                "Images",
                f"{gemini_images['count']:,} / {gemini_images['limit']:,}",
                frees,
                used_pct=float(gemini_images.get("used") or 0.0),
            ))

        flow_acc = _flow_for_gemini(engine, usage, flow)
        if flow_acc is not None:
            fm = flow_metric(flow_acc)
            if fm is not None:
                lbl, val, meta, pct_val = fm
                menu.addItem_(metric_row(lbl, val, meta, used_pct=pct_val))
            if flow_acc.get("error"):
                menu.addItem_(note_row(f"Flow: {why(flow_acc)}", level=1))

        colab_acc = _colab_for_gemini(engine, usage, colab)
        if colab_acc is not None:
            cm = colab_metric(colab_acc)
            if cm is not None:
                lbl, val, meta, pct_val = cm
                menu.addItem_(metric_row(lbl, val, meta, used_pct=pct_val))
            if colab_acc.get("error"):
                menu.addItem_(note_row(f"Colab: {why(colab_acc)}", level=1))

    if fish:
        menu.addItem_(NSMenuItem.separatorItem())
    for idx, account in enumerate(fish or []):
        menu.addItem_(header_row(
            account["name"],
            pie(fish_share(account), ROW_ICON_SIZE),
            top_gap=5.0 if idx > 0 else 0.0,
        ))
        for lbl, val, meta, pct_val in fish_metrics(account):
            menu.addItem_(metric_row(lbl, val, meta, used_pct=pct_val))
        if account.get("error"):
            menu.addItem_(note_row(why(account), level=1))
    menu.addItem_(NSMenuItem.separatorItem())
    menu.addItem_(choices(report, shown, target))
    return menu


class Picker(NSObject):
    """What the "Show in the menu bar" items call when one is chosen. AppKit
    sends a selector to an Objective-C object rather than calling a Python
    function, so this hands the choice on to `chosen`."""

    def choose_(self, item):
        self.chosen(str(item.representedObject()))


class UsageBar:
    """The pie in the menu bar and the menu it opens. AppKit's, so only ever
    touched on the main thread."""

    def __init__(self, settings: Path = SETTINGS) -> None:
        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        self.menu = NSMenu.alloc().init()
        # Every row is there to be read, so none is greyed for having no action.
        self.menu.setAutoenablesItems_(False)
        # Seed a placeholder item immediately: macOS AppKit refuses to open a 0-item NSMenu while the
        # first background poll is still in flight.
        self.menu.addItem_(row("Loading usage…", enabled=False))
        self.item.setMenu_(self.menu)
        self.item.button().setImage_(pie(None, ICON_SIZE))
        self.settings = settings
        self.shown = load_shown(settings)
        self.report: dict | None = None
        self.fish: list[dict] | None = None
        self.flow: list[dict] | None = None
        self.colab: list[dict] | None = None
        self.picker = Picker.alloc().init()
        self.picker.chosen = self.choose

    def show(self, report: dict | None, fish: list[dict] | None = None,
             flow: list[dict] | None = None, colab: list[dict] | None = None) -> None:
        self.report = report
        if fish is not None:
            self.fish = fish
        if flow is not None:
            self.flow = flow
        if colab is not None:
            self.colab = colab
        self.item.button().setImage_(pie(icon_share(report, self.shown), ICON_SIZE))
        fill(self.menu, report, self.shown, self.picker, codex_pictures(report), agy_images.window(),
             self.fish, self.flow, self.colab)

    def choose(self, shown: str) -> None:
        """"Show in the menu bar" was set to `shown`: kept for the next start
        and drawn now, not at the next reading."""
        self.shown = shown
        save_shown(shown, self.settings)
        self.show(self.report, self.fish, self.flow, self.colab)


def pause(follow_up_at: float | None) -> float:
    """How long to wait for the next reading: POLL_SECONDS, or only until the
    hour a refusal said to come back where that is sooner."""
    if follow_up_at is None:
        return POLL_SECONDS
    return min(POLL_SECONDS, max(follow_up_at - time.time(), 0))


def watch(read: Callable[[], dict], show: Callable[..., None],
          follow_up: Callable[[], float | None] = lambda: None,
          read_fish: Callable[[], list[dict]] | None = None,
          read_flow: Callable[[], list[dict]] | None = None,
          read_colab: Callable[[], list[dict]] | None = None) -> None:
    """Reads usage every POLL_SECONDS for as long as the app runs, or sooner
    where `follow_up` names the hour a refusal said to come back, and hands
    each report to `show`, one reading at a time so slow ones never pile up. A
    reading that blows up is shown as None, its traceback left in the log,
    rather than ending the watching."""
    def _safe_call(fn, default):
        try:
            return fn()
        except Exception:
            traceback.print_exc()
            return default

    while True:
        if read_fish is None and read_flow is None and read_colab is None:
            report = _safe_call(read, None)
            show(report)
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                fut_report = pool.submit(_safe_call, read, None)
                fut_fish = pool.submit(_safe_call, read_fish, None) if read_fish is not None else None
                fut_flow = pool.submit(_safe_call, read_flow, None) if read_flow is not None else None
                fut_colab = pool.submit(_safe_call, read_colab, None) if read_colab is not None else None
                report = fut_report.result()
                fish = fut_fish.result() if fut_fish is not None else None
                flow = fut_flow.result() if fut_flow is not None else None
                colab = fut_colab.result() if fut_colab is not None else None
            if read_colab is not None:
                show(report, fish, flow, colab)
            elif read_flow is not None:
                show(report, fish, flow)
            else:
                show(report, fish)
        time.sleep(pause(follow_up()))


def main() -> int:
    # No Dock icon and no app menu: only the status item.
    NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    bar = UsageBar()
    usage = Usage(accounts=list, shared=SHARED, cache_seconds=300)
    extra = ExtraAccounts()
    fish = fish_usage.FishUsage()
    flow = flow_usage.FlowUsage()
    colab = colab_usage.ColabUsage()
    # The reading happens off the main thread, so a slow one never holds the
    # menu bar up, and each report is drawn back on it.
    threading.Thread(target=watch, args=(partial(read_codex_gemini, usage, extra), partial(AppHelper.callAfter, bar.show),
                                         usage.follow_up_at, fish.read, flow.read, colab.read),
                     daemon=True).start()
    # Ctrl+C quits one started by hand. A crash ends the process for launchd to
    # start again, rather than asking in a panel whether to carry on.
    AppHelper.runEventLoop(installInterrupt=True, unexpectedErrorAlert=lambda: False)
    return 0


if __name__ == "__main__":
    sys.exit(main())

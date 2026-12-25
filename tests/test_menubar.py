import time
from types import SimpleNamespace

import pytest
from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSBitmapImageRep, NSControlStateValueOn,
                    NSDeviceRGBColorSpace, NSGraphicsContext, NSMenu)

import menubar
from menubar import (AUTO, POLL_SECONDS, Picker, clock, fill, icon_share, load_shown, pause, pie, read_codex_gemini,
                     save_shown, watch)
from usage import Usage

HOUR = 60 * 60
SIZE = 18
# Inside the pie, a pixel into each quarter of it, (0, 0) being the top left.
UPPER_RIGHT, LOWER_RIGHT, LOWER_LEFT, UPPER_LEFT = (11, 6), (11, 11), (6, 11), (6, 6)
# On the ring, at twelve o'clock.
RING = (9, 1)


def usage(*windows: tuple, ok: bool = True, error: str | None = None, checked_at: float | None = None,
          **more) -> dict:
    """One CLI's part of the answer, each window given as (key, label, used, resets_at)."""
    return {"ok": ok, "error": error, "checked_at": checked_at, "tried_at": checked_at,
            "windows": [{"key": key, "label": label, "span": "", "used": used, "resets_at": resets_at}
                        for key, label, used, resets_at in windows], **more}


def answer(engine: str | None = "codex") -> dict:
    """A usage report with Codex and Gemini (plus stale Claude keys ignored by the menu bar)."""
    now = time.time()
    return {
        "engine": engine, "fallback_at": 95.0, "claude_back_at": now + 30 * HOUR,
        "claude": usage(("five_hour", "Session", 0.0, None), ("seven_day", "Weekly", 100.0, now + 30 * HOUR),
                        error="usage endpoint said 429", checked_at=now - 2 * HOUR),
        "accounts": [usage(("five_hour", "Session", 8.4, now + 2 * HOUR), ("seven_day", "Weekly", 34.0, now + 50 * HOUR),
                           checked_at=now, name="claude2", home="~/.claude-2", back_at=None)],
        "codex": usage(("primary", "Weekly", 60.0, now + 70 * HOUR), checked_at=now, home="~/.codex-5", back_at=None),
        "gemini": usage(ok=False, error="agy isn't signed in", back_at=None),
    }


def rows(menu: NSMenu) -> list[tuple[str, bool, bool]]:
    """A menu a row at a time: its title, indented a level for a window, whether
    it is ticked and whether it is greyed. A separator is an empty greyed row."""
    return [("  " * item.indentationLevel() + item.title(), item.state() == NSControlStateValueOn, not item.isEnabled())
            for item in menu.itemArray()]


def drawn(image) -> NSBitmapImageRep:
    """The pie drawn at a pixel a point."""
    bitmap = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, SIZE, SIZE, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap))
    image.drawInRect_(((0, 0), (SIZE, SIZE)))
    NSGraphicsContext.restoreGraphicsState()
    return bitmap


def filled(bitmap: NSBitmapImageRep, *pixels: tuple[int, int]) -> list[bool]:
    return [bitmap.colorAtX_y_(x, y).alphaComponent() > 0.5 for x, y in pixels]


class Enough(Exception):
    pass


@pytest.fixture
def waits(monkeypatch) -> list[float]:
    """Every wait watch() makes between readings, the second ending it."""
    waited = []

    def sleep(seconds):
        waited.append(seconds)
        if len(waited) == 2:
            raise Enough

    monkeypatch.setattr(menubar, "time", SimpleNamespace(sleep=sleep, time=time.time))
    return waited


def test_the_pie_is_the_weekly_window_of_the_cli_the_next_pass_opens_on():
    assert icon_share(answer()) == pytest.approx(0.6)
    gemini_active = {
        **answer(engine="gemini"),
        "gemini": usage(("five_hour", "Session", 7.0, None), ("seven_day", "Weekly", 46.0, None), checked_at=time.time()),
    }
    assert icon_share(gemini_active) == pytest.approx(0.46)
    codex_both = {
        **answer(engine="codex"),
        "codex": usage(("primary", "Session", 10.0, None), ("secondary", "Weekly", 72.0, None), checked_at=time.time()),
    }
    assert icon_share(codex_both) == pytest.approx(0.72)


def test_a_cli_with_only_a_weekly_window_fills_the_pie_with_that_one():
    assert icon_share(answer(engine="codex")) == pytest.approx(0.6)


def test_the_pie_is_full_while_every_cli_is_spent_since_the_next_pass_waits():
    assert icon_share(answer(engine=None)) == 1


def test_there_is_nothing_to_fill_the_pie_with_while_usage_cant_be_read_or_a_reading_failed():
    assert icon_share(None) is None
    assert icon_share(answer(engine="gemini")) is None


def test_the_menu_lists_every_cli_with_its_windows_as_the_share_used_ticking_the_one_passes_open_on():
    report = answer()
    claude = report["claude"]
    codex = report["codex"]

    assert rows(fill(NSMenu.alloc().init(), report)) == [
        ("Claude", False, False),
        ("  Session 0%", False, False),
        (f"  Weekly 100% ({clock(claude['windows'][1]['resets_at'])})", False, False),
        (f"  Last read {clock(claude['checked_at'])} and not refreshing: usage endpoint said 429", False, True),
        ("", False, True),
        ("Codex", True, False),
        (f"  Text+Img 60% ({clock(codex['windows'][0]['resets_at'])})", False, False),
        ("", False, True),
        ("Gemini 1 · billpratt99@gmail.com (Mac)", False, False),
        ("  agy isn't signed in", False, True),
        ("", False, True),
        ("Show in the menu bar", False, False),
    ]


def test_secondary_codex_and_remote_gemini_slots_show_email_and_boxes(tmp_path):
    import codex_usage
    import gemini_usage

    c2 = tmp_path / ".codex-images-2"
    c2.mkdir()
    (c2 / "auth.json").write_text("{}", encoding="utf-8")
    assert codex_usage.extra_codex_homes(tmp_path) == [("codex-2", "Codex 2", c2)]

    polled_slots: list[str] = []

    def _read_remote(slot):
        polled_slots.append(slot.key)
        return [
            {"key": "five_hour", "label": "Session", "span": "5h", "used": 0.0, "resets_at": None},
            {"key": "seven_day", "label": "Weekly", "span": "7d", "used": 0.0, "resets_at": None},
        ]

    extra = menubar.ExtraAccounts(
        codex_homes=lambda: [("codex-2", "Codex 2", c2)],
        gemini_slots=gemini_usage.extra_gemini_slots,
        read_codex=lambda _h: [{"key": "primary", "label": "Weekly", "span": "7d", "used": 17.0, "resets_at": None}],
        read_remote_gemini=_read_remote,
        read_primary_credits=lambda: 500,
        read_remote_credits=lambda _s: 250,
    )
    codex_extra, gemini_extra = extra.read()
    # Both Slot 2 (johnsthinkpad) and Slot 3 (laptop-klgspq8b) are polled now.
    assert polled_slots == ["gemini-2", "gemini-3"]
    report = {**answer(), "gemini": {**answer()["gemini"], "ai_credits": extra.primary_credits()}, "codex_extra": codex_extra, "gemini_extra": gemini_extra}
    menu = fill(NSMenu.alloc().init(), report, shown="gemini-2")
    titles = [title for title, _, _ in rows(menu)]
    assert "Codex" in titles and "Codex 2" in titles
    assert "Gemini 1 · billpratt99@gmail.com (Mac)" in titles
    assert any("Credits 500" in t for t in titles)
    assert "Gemini 2 · johnpratt439@gmail.com (ThinkPad)" in titles
    assert any("Credits 250" in t for t in titles)
    assert "Gemini 3 · xxth3xb1llyxx@gmail.com (Laptop)" in titles
    assert "  Appeal pending — not polled" not in titles
    assert (
        titles.index("Codex")
        < titles.index("Codex 2")
        < titles.index("Gemini 1 · billpratt99@gmail.com (Mac)")
        < titles.index("Gemini 2 · johnpratt439@gmail.com (ThinkPad)")
        < titles.index("Gemini 3 · xxth3xb1llyxx@gmail.com (Laptop)")
    )
    assert all(
        item.view().frame().size.width == menubar.MENU_WIDTH
        for item in menu.itemArray()
        if item.view() is not None
    )
    assert icon_share(report, shown="codex-2") == pytest.approx(0.17)
    assert icon_share(report, shown="gemini-2") == pytest.approx(0.0)


def test_every_cli_in_the_menu_has_a_pie_of_its_own():
    menu = fill(NSMenu.alloc().init(), answer())
    names = [item for item in menu.itemArray()
             if item.indentationLevel() == 0 and item.isEnabled() and not item.isSeparatorItem() and not item.hasSubmenu()]

    assert [item.title() for item in names] == ["Claude", "Codex", "Gemini 1 · billpratt99@gmail.com (Mac)"]
    assert all(item.image() is not None and item.image().isTemplate() for item in names)


def test_the_menu_says_the_next_pass_waits_and_ticks_nothing_while_every_cli_is_spent():
    menu = rows(fill(NSMenu.alloc().init(), answer(engine=None)))

    assert menu[:3] == [("Every CLI's usage is spent: the next pass waits", False, True),
                        ("", False, True),
                        ("Claude", False, False)]
    assert not any(ticked for _, ticked, _ in menu)


def test_each_answer_replaces_the_menu_and_one_that_never_came_says_why():
    menu = fill(NSMenu.alloc().init(), answer())

    assert rows(fill(menu, None)) == [
        ("Couldn't read the usage windows: menubar.log says why", False, True),
    ]


def test_the_pie_fills_clockwise_from_twelve_oclock():
    quarter = drawn(pie(0.25, SIZE))
    half = drawn(pie(0.5, SIZE))

    assert filled(quarter, UPPER_RIGHT, LOWER_RIGHT, LOWER_LEFT, UPPER_LEFT) == [True, False, False, False]
    assert filled(half, UPPER_RIGHT, LOWER_RIGHT, LOWER_LEFT, UPPER_LEFT) == [True, True, False, False]


def test_a_full_pie_is_filled_all_round_and_an_empty_one_is_its_ring_alone():
    assert filled(drawn(pie(1.0, SIZE)), UPPER_RIGHT, LOWER_RIGHT, LOWER_LEFT, UPPER_LEFT) == [True] * 4
    assert filled(drawn(pie(0, SIZE)), RING, UPPER_RIGHT, LOWER_RIGHT, LOWER_LEFT, UPPER_LEFT) == [True] + [False] * 4


def test_the_pie_with_nothing_to_show_is_a_faint_ring_and_every_pie_takes_the_menu_bars_color():
    faint = drawn(pie(None, SIZE))

    assert 0 < faint.colorAtX_y_(*RING).alphaComponent() < 0.5
    assert filled(faint, UPPER_RIGHT, LOWER_RIGHT, LOWER_LEFT, UPPER_LEFT) == [False] * 4
    assert pie(None, SIZE).isTemplate() and pie(0.5, SIZE).isTemplate()


def test_the_menu_shows_what_it_reads_itself_with_nothing_else_running(monkeypatch, tmp_path):
    monkeypatch.setattr(menubar.codex_usage, "CODEX_HOME", tmp_path / ".codex-images")  # signed in nowhere
    claude_json = tmp_path / ".claude.json"
    claude_json.write_text('{"oauthAccount": {"emailAddress": "john@john-pratt.com"}}', encoding="utf-8")
    monkeypatch.setattr(menubar, "claude_login_name", lambda base="Claude": menubar.claude_login_name.__wrapped__(base, claude_json) if hasattr(menubar.claude_login_name, "__wrapped__") else f"{base} · john@john-pratt.com")
    usage = Usage(read=lambda: {"five_hour": {"utilization": 18.0, "resets_at": None},
                                "seven_day": {"utilization": 42.0, "resets_at": None}},
                  read_codex=lambda: [{"key": "five_hour", "label": "Session", "span": "", "used": 12.0, "resets_at": None}],
                  read_gemini=lambda: [{"key": "five_hour", "label": "Session", "span": "", "used": 25.0, "resets_at": None}],
                  accounts=list)
    report = read_codex_gemini(usage)

    assert icon_share(report) == pytest.approx(0.42)
    assert rows(fill(NSMenu.alloc().init(), report)) == [
        ("Claude · john@john-pratt.com", True, False),
        ("  Session 18%", False, False),
        ("  Weekly 42%", False, False),
        ("", False, True),
        ("Codex", False, False),
        ("  Session 12%", False, False),
        ("", False, True),
        ("Gemini 1 · billpratt99@gmail.com (Mac)", False, False),
        ("  Session 25%", False, False),
        ("", False, True),
        ("Show in the menu bar", False, False),
    ]


def test_watch_hands_each_reading_to_the_menu_bar_and_waits_between_readings(waits):
    shown = []

    with pytest.raises(Enough):
        watch(lambda: {"engine": "claude"}, shown.append)

    assert shown == [{"engine": "claude"}] * 2
    assert waits == [POLL_SECONDS] * 2


def test_a_reading_that_blows_up_shows_as_nothing_read_and_the_watching_carries_on(waits, capsys):
    readings = iter([RuntimeError("the Keychain fell over"), {"engine": "claude"}])
    shown = []

    def read():
        found = next(readings)
        if isinstance(found, Exception):
            raise found
        return found

    with pytest.raises(Enough):
        watch(read, shown.append)

    assert shown == [None, {"engine": "claude"}]
    assert "the Keychain fell over" in capsys.readouterr().err


def test_the_next_reading_waits_only_until_a_refusal_said_to_come_back_where_that_is_sooner():
    now = time.time()

    assert pause(None) == POLL_SECONDS
    assert pause(now + 10 * POLL_SECONDS) == POLL_SECONDS
    assert pause(now + 5) == pytest.approx(5, abs=1)
    assert pause(now - 5) == 0


def test_watch_follows_a_refusal_up_the_moment_it_said_to(waits):
    with pytest.raises(Enough):
        watch(lambda: {"engine": "claude"}, lambda report: None, follow_up=lambda: time.time() + 5)

    assert waits == [pytest.approx(5, abs=1)] * 2


def test_the_icon_can_show_any_one_cli_instead_of_the_one_the_next_pass_opens_on():
    assert icon_share(answer(), "codex") == pytest.approx(0.6)
    # Its own session window, not a full pie, while every CLI is spent.
    assert icon_share(answer(engine=None), "codex") == pytest.approx(0.6)
    # A faint ring for one whose reading failed.
    assert icon_share(answer(), "gemini") is None


def test_a_cli_gone_from_the_answer_shows_as_the_default():
    assert icon_share(answer(), "claude2") == icon_share(answer(), AUTO) == pytest.approx(0.6)


def test_show_in_the_menu_bar_offers_the_default_and_every_cli_ticking_the_one_shown():
    def offered(shown: str) -> list[tuple[str, bool]]:
        submenu = fill(NSMenu.alloc().init(), answer(), shown).itemArray()[-1].submenu()
        return [(item.title(), item.state() == NSControlStateValueOn) for item in submenu.itemArray()]

    assert offered("codex") == [
        ("The CLI the next pass opens on", False),
        ("Claude", False),
        ("Codex", True),
        ("Gemini 1 · billpratt99@gmail.com (Mac)", False),
    ]
    assert [ticked for _, ticked in offered(AUTO)] == [True, False, False, False]
    assert [ticked for _, ticked in offered("claude")] == [False, True, False, False]
    assert [ticked for _, ticked in offered("claude2")] == [True, False, False, False]


def test_choosing_one_hands_it_to_the_menu_bar():
    # A chosen item's action goes through the app, as it does in the menu bar;
    # accessory, as main() makes it, so no Dock icon comes up.
    NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    picker = Picker.alloc().init()
    chosen = []
    picker.chosen = chosen.append
    submenu = fill(NSMenu.alloc().init(), answer(), AUTO, picker).itemArray()[-1].submenu()

    submenu.performActionForItemAtIndex_(1)
    submenu.performActionForItemAtIndex_(2)
    submenu.performActionForItemAtIndex_(0)

    assert chosen == ["claude", "codex", AUTO]


def test_the_choice_is_kept_between_starts_and_is_the_default_until_one_is_made(tmp_path):
    settings = tmp_path / "settings.json"
    assert load_shown(settings) == AUTO

    save_shown("claude2", settings)
    assert load_shown(settings) == "claude2"

    settings.write_text("{not json")
    assert load_shown(settings) == AUTO


def test_the_days_codex_pictures_are_a_row_under_each_codex_login():
    day = {"count": 44, "limit": 6400, "used": 44 / 64.0, "resets_at": time.time() + HOUR}
    report = answer()
    report["codex"] = {**report["codex"], "folder": ".codex-images", "plan": "pro"}
    reset_at = time.time() + 10 * HOUR
    report["codex_extra"] = [
        usage(("primary", "Weekly", 100.0, reset_at), checked_at=time.time(),
              key="codex-2", name="Codex 2 · billpratt99@gmail.com (Pro 5x)", folder=".codex-images-2", plan="prolite"),
        usage(("primary", "Weekly", 100.0, reset_at), checked_at=time.time(),
              key="codex-3", name="Codex 3 · zero@example.com", folder=".codex-images-3"),
    ]
    images = {
        ".codex-images": day,
        ".codex-images-2": {**day, "count": 7, "limit": 1600},
        ".codex-images-3": {**day, "count": 0, "limit": 1600},
    }
    menu = rows(fill(NSMenu.alloc().init(), report, images=images))
    codex = menu.index(("Codex", True, False))
    assert any("Images 44 / 6,400 (shared w/ 7d)" in t for t, _, _ in menu[codex + 1 : codex + 4])
    second = menu.index(("Codex 2 · billpratt99@gmail.com (Pro 5x)", False, False))
    assert any(f"Images 0 left (7) ({clock(reset_at)})" in t for t, _, _ in menu[second + 1 : second + 4])
    third = menu.index(("Codex 3 · zero@example.com", False, False))
    assert any(f"Images 0 left ({clock(reset_at)})" in t for t, _, _ in menu[third + 1 : third + 4])
    assert ("Codex images", False, False) not in menu
    without = rows(fill(NSMenu.alloc().init(), answer()))
    assert all("Images" not in title for title, _, _ in without)


def test_fish_audio_accounts_show_api_credit_and_monthly_package_quota():
    resets = time.time() + 12 * 24 * HOUR
    fish = [
        {"name": "Fish Audio", "ok": True, "error": None, "checked_at": time.time(),
         "available_credit": 66.04, "cumulative_top_up": 100.0, "package_type": "plus",
         "package_balance": 250000, "package_total": 250000, "resets_at": resets, "used": 33.96},
        {"name": "Fish Audio 2", "ok": False, "error": "Fish Audio API said 401", "checked_at": time.time(),
         "available_credit": None, "cumulative_top_up": None, "package_type": None,
         "package_balance": None, "package_total": None, "resets_at": None, "used": None},
    ]
    menu = rows(fill(NSMenu.alloc().init(), answer(), fish=fish))
    i = menu.index(("Fish Audio", False, False))
    assert menu[i + 1] == ("  API $66.04 / $100", False, False)
    assert menu[i + 2] == (f"  Plus 250k / 250k ({clock(resets)})", False, False)
    j = menu.index(("Fish Audio 2", False, False))
    assert menu[j + 1] == ("  Fish Audio API said 401", False, True)


def test_google_flow_quota_nests_under_its_matching_gemini_login():
    resets = time.time() + 12 * 24 * HOUR
    report = answer()
    report["gemini"]["email"] = "billpratt99@gmail.com"
    report["gemini_extra"] = [
        {"key": "gemini-2", "name": "Gemini 2 · johnpratt439@gmail.com (Pratt Solutions)",
         "email": "johnpratt439@gmail.com", "ok": True, "error": None, "checked_at": time.time(),
         "windows": [{"key": "five_hour", "label": "Session", "used": 10.0, "resets_at": None}], "back_at": None},
        {"key": "gemini-3", "name": "Gemini 3 · xxth3xb1llyxx@gmail.com (Laptop)",
         "email": "xxth3xb1llyxx@gmail.com", "ok": False, "error": "Appeal pending — not polled", "checked_at": None,
         "windows": [], "back_at": None},
    ]
    flow = [
        {"key": "flow-1", "name": "Flow 1 · billpratt99@gmail.com (ThinkPad, Mac)",
         "email": "billpratt99@gmail.com", "tier": "ultra", "credits_used": 8866,
         "monthly_limit": 25000, "used": 35.5, "videos": 582, "resets_at": resets, "ok": True, "error": None},
        {"key": "flow-2", "name": "Flow 2 · johnpratt439@gmail.com (Pratt Solutions)",
         "email": "johnpratt439@gmail.com", "tier": "ultra", "credits_used": 18,
         "monthly_limit": 25000, "used": 0.1, "videos": 1, "resets_at": resets, "ok": True, "error": None},
        {"key": "flow-3", "name": "Flow 3 · xxth3xb1llyxx@gmail.com (Laptop-KLGSPQ8B)",
         "email": "xxth3xb1llyxx@gmail.com", "tier": "ultra", "credits_used": 0,
         "monthly_limit": 25000, "used": 0.0, "videos": 0, "resets_at": resets, "ok": True, "error": None},
    ]
    menu = rows(fill(NSMenu.alloc().init(), report, flow=flow))
    titles = [title for title, _, _ in menu]
    assert not any(t.startswith("Flow 1") or t.startswith("Flow 2") or t.startswith("Flow 3") for t in titles)

    g1 = titles.index("Gemini 1 · billpratt99@gmail.com (Mac)")
    assert f"  Flow 8,866 / 25k (36% · 582v · {clock(resets)})" in titles[g1 + 1 : g1 + 4]

    g2 = titles.index("Gemini 2 · johnpratt439@gmail.com (Pratt Solutions)")
    assert titles[g2 + 2] == f"  Flow 18 / 25k (0% · 1v · {clock(resets)})"

    g3 = titles.index("Gemini 3 · xxth3xb1llyxx@gmail.com (Laptop)")
    assert titles[g3 + 1] == "  Appeal pending — not polled"
    assert titles[g3 + 2] == f"  Flow 0 / 25k (0% · {clock(resets)})"


def test_usage_bar_seeds_placeholder_item_so_menu_opens_immediately(tmp_path):
    NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    bar = menubar.UsageBar(settings=tmp_path / "settings.json")
    assert bar.menu.numberOfItems() >= 1
    assert bar.menu.itemAtIndex_(0).title() == "Loading usage…"


def test_watch_runs_report_fish_and_flow_polls_together(waits):
    shown = []
    with pytest.raises(Enough):
        watch(
            lambda: {"engine": "codex"},
            lambda r, f, fl: shown.append((r, f, fl)),
            read_fish=lambda: [{"name": "Fish Audio"}],
            read_flow=lambda: [{"key": "flow-1"}],
        )
    assert shown == [
        ({"engine": "codex"}, [{"name": "Fish Audio"}], [{"key": "flow-1"}]),
        ({"engine": "codex"}, [{"name": "Fish Audio"}], [{"key": "flow-1"}]),
    ]


def test_a_long_row_is_cut_short_on_one_line_with_its_whole_text_as_the_tooltip():
    error = "ssh johnsthinkpad: Command timed out after 20s: " + "x" * 200 + "\nsecond line"
    long = menubar.row(error, level=1, enabled=False)
    assert len(long.title()) <= menubar.MAX_ROW and long.title().endswith("…") and "\n" not in long.title()
    assert long.toolTip() == error
    assert long.isEnabled()  # so hovering it shows the tooltip; it's greyed by its colour instead
    assert long.attributedTitle().string() == long.title()
    short = menubar.row("Weekly 100% (Mon 3:37 PM)", level=1, enabled=False)
    assert short.title() == "Weekly 100% (Mon 3:37 PM)" and short.toolTip() is None and not short.isEnabled()


def test_menu_width_stays_pinned_to_menu_width_with_long_notes_and_submenu():
    report = {
        "engine": "codex",
        "codex": {
            "ok": True,
            "error": None,
            "name": "Codex · john@john-pratt.com",
            "folder": ".codex-images",
            "windows": [{"key": "seven_day", "label": "Weekly", "used": 10.0, "resets_at": 1797900000}],
        },
        "gemini": {
            "ok": True,
            "error": "SSH to johnsthinkpad timed out after 30s because load was very high on the farm box",
            "checked_at": 1797777000,
            "name": "Gemini 1 · billpratt99@gmail.com (Mac)",
            "email": "billpratt99@gmail.com",
            "windows": [{"key": "five_hour", "label": "Session", "used": 14.0, "resets_at": 1797780000}],
        },
    }
    flow = [{
        "key": "flow-1",
        "email": "billpratt99@gmail.com",
        "credits_used": 1208,
        "monthly_limit": 25000,
        "used": 5.0,
        "videos": 63,
        "resets_at": 1798700000,
        "ok": True,
        "checked_at": 1797777000,
        "error": "johnsthinkpad timed out while reading flow credits from chrome profile",
    }]
    menu = NSMenu.alloc().init()
    menubar.fill(menu, report, menubar.AUTO, None, None, None, None, flow)
    assert menu.size().width == menubar.MENU_WIDTH

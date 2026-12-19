import asyncio

from memserv.tui import MemservAdminApp

PH = "green kettle 77 morning"


def go(coro):
    """Run one async Pilot scenario. No pytest-asyncio needed for a handful of UI tests."""
    return asyncio.run(coro)


def test_first_run_creates_the_admin_then_reaches_the_dashboard(svc):
    async def body():
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            assert type(app.screen).__name__ == "CreateAdminScreen"
            app.screen.query_one("#name").value = "Mia Acme"
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p1").value = PH
            app.screen.query_one("#p2").value = PH
            await pilot.click("#go")
            await pilot.pause()
            assert type(app.screen).__name__ == "DashboardScreen"
            assert app.who == "Mia Acme"
    go(body())
    assert svc.tokens.verify_login("mia@acme.test", PH) == "Mia Acme"
    assert svc.tokens.role_of("Mia Acme") == "admin"


def test_mismatched_passphrase_shows_an_error_and_creates_nobody(svc):
    async def body():
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#name").value = "Mia"
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p1").value = PH
            app.screen.query_one("#p2").value = "a different phrase entirely"
            await pilot.click("#go")
            await pilot.pause()
            assert "not the same" in str(app.screen.query_one("#err").render())
            assert type(app.screen).__name__ == "CreateAdminScreen"
    go(body())
    assert svc.tokens.find_person("mia@acme.test") is None


def test_login_then_wrong_passphrase_is_refused(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")

    async def body():
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            assert type(app.screen).__name__ == "LoginScreen"
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = "wrong wrong wrong"
            await pilot.click("#go")
            await pilot.pause()
            assert "not recognised" in str(app.screen.query_one("#err").render())
            app.screen.query_one("#p").value = PH
            await asyncio.sleep(0.4)  # Button needs real time between two clicks on the same one (its press animation)
            await pilot.click("#go")
            await pilot.pause()
            assert type(app.screen).__name__ == "DashboardScreen" and app.who == "Mia"
    go(body())


def test_people_panel_promotes_a_user_and_preserves_selection_across_reload(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")
    svc.tokens.add_person("Anna", "anna@acme.test", PH, "user", ("**",), ())

    async def body():
        from textual.coordinate import Coordinate
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            table = app.screen.query_one("#people-table")
            table.cursor_coordinate = Coordinate(row=1, column=0)  # Anna
            await pilot.pause()
            await pilot.click("#role")
            await pilot.pause()
            assert table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value == "Anna"  # selection kept
    go(body())
    assert svc.tokens.role_of("Anna") == "admin"


def test_people_panel_refuses_to_remove_yourself_or_the_last_admin(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")

    async def body():
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            await pilot.click("#remove")
            await pilot.pause()
            assert "cannot remove yourself" in str(app.screen.query_one("#people-msg").render())
            assert type(app.screen).__name__ == "DashboardScreen"  # no confirm modal was opened
    go(body())
    assert svc.tokens.find_person("mia@acme.test") is not None


def test_people_panel_removes_someone_else_after_confirming_and_ends_their_access(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")
    svc.tokens.add_person("Anna", "anna@acme.test", PH, "user", ("**",), ())
    sid = svc.sessions.create("Anna")

    async def body():
        from textual.coordinate import Coordinate
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            table = app.screen.query_one("#people-table")
            table.cursor_coordinate = Coordinate(row=1, column=0)  # Anna
            await pilot.pause()
            await pilot.click("#remove")
            await pilot.pause()
            assert type(app.screen).__name__ == "ConfirmModal"
            await pilot.click("#yes")
            await pilot.pause()
            assert type(app.screen).__name__ == "DashboardScreen"
    go(body())
    assert svc.tokens.find_person("anna@acme.test") is None
    assert svc.sessions.get(sid) is None


def test_people_panel_resets_a_passphrase_and_ends_old_access(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")
    svc.tokens.add_person("Anna", "anna@acme.test", PH, "user", ("**",), ())
    NEW = "brand new secret phrase"

    async def body():
        from textual.coordinate import Coordinate
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            table = app.screen.query_one("#people-table")
            table.cursor_coordinate = Coordinate(row=1, column=0)  # Anna
            await pilot.pause()
            await pilot.click("#reset")
            await pilot.pause()
            assert type(app.screen).__name__ == "ResetPassphraseModal"
            app.screen.query_one("#p1").value = NEW
            app.screen.query_one("#p2").value = NEW
            await pilot.click("#go")
            await pilot.pause()
            assert type(app.screen).__name__ == "DashboardScreen"
    go(body())
    assert svc.tokens.verify_login("anna@acme.test", PH) is None
    assert svc.tokens.verify_login("anna@acme.test", NEW) == "Anna"


def test_invites_panel_creates_a_link_with_the_chosen_limits(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")

    async def body():
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            await pilot.click("#nav-invites")
            await pilot.pause()
            assert app.screen.query_one("#content").current == "invites"
            await pilot.click("#new")
            await pilot.pause()
            app.screen.query_one("#days").value = "3"
            app.screen.query_one("#uses").value = "9"
            await pilot.click("#go")
            await pilot.pause()
            assert "/join/" in str(app.screen.query_one("#invites-msg").render())
    go(body())
    rows = svc.invites.list()
    assert len(rows) == 1 and rows[0]["max_uses"] == 9 and rows[0]["by"] == "Mia"


def test_status_panel_shows_the_address_and_counts(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")

    async def body():
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            await pilot.click("#nav-status")
            await pilot.pause()
            text = str(app.screen.query_one("#status-text").render())
            assert "people: 1" in text and svc.base_url() in text
    go(body())


def test_status_panel_shows_managed_interest_when_set(svc, monkeypatch):
    monkeypatch.setenv("MEMSERV_MANAGED_INTEREST", "yes")
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")

    async def body():
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            await pilot.click("#nav-status")
            await pilot.pause()
            text = str(app.screen.query_one("#status-text").render())
            assert "managed service: interest noted" in text
    go(body())


def test_sessions_panel_previews_and_reverts_with_a_note_skipped(svc, vault):
    from textual.coordinate import Coordinate
    from memserv.auth import Principal
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")
    writer = Principal("codex", read=("**",), write=("Inbox/**", "00 OS/04 Sessions/**"))
    svc.write_note(writer, "Inbox/A.md",
                   "---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-16\n---\n# A\n\nbody\n")
    svc.write_note(writer, "Inbox/B.md",
                   "---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-16\n---\n# B\n\nbody\n")
    svc.log_session(writer, "codex", "did stuff", "created A and B", "shared")

    async def body():
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            await pilot.click("#nav-sessions")
            await pilot.pause()
            st = app.screen.query_one("#sessions-table")
            st.cursor_coordinate = Coordinate(row=0, column=0)
            await pilot.click("#review-session")
            await pilot.pause()
            nt = app.screen.query_one("#session-notes-table")
            assert nt.row_count == 2
            nt.cursor_coordinate = Coordinate(row=0, column=0)
            await pilot.click("#toggle-skip")  # skip the first note
            await pilot.pause()
            await pilot.click("#revert-session")
            await pilot.pause()
            await pilot.click("#yes")
            await pilot.pause()
            msg = str(app.screen.query_one("#sessions-msg").render())
            assert "Reverted 1" in msg
    go(body())
    kept = {p for p in ("Inbox/A.md", "Inbox/B.md") if (vault / p).exists()}
    assert len(kept) == 1


def test_dashboard_always_shows_the_support_email_footer(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",), "private")

    async def body():
        from memserv.service import SUPPORT_EMAIL
        app = MemservAdminApp(svc)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app.screen.query_one("#email").value = "mia@acme.test"
            app.screen.query_one("#p").value = PH
            await pilot.click("#go")
            await pilot.pause()
            assert SUPPORT_EMAIL in str(app.screen.query_one("#support-footer").render())
    go(body())

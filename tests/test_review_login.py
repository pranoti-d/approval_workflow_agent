"""The review screen over real HTTP: nothing is shown or decided without a sign-in,
and the name on a decision is the signed-in user."""
import http.client
import re
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

import pytest

PASSWORD = {"asha": "asha's long password", "ravi": "ravi's long password"}


@pytest.fixture()
def screen(tmp_path, monkeypatch):
    """A seeded scratch copy with one agent run (models off), two users, and the screen on a free port."""
    import json

    import agent.config as config
    import agent.db as db
    from agent import sample

    work = tmp_path / "work.db"
    monkeypatch.setattr(config, "WORK_DB", work)
    monkeypatch.setattr(db, "WORK_DB", work)
    monkeypatch.setattr(config, "PDFS", tmp_path / "pdfs")
    monkeypatch.setattr(config, "REGISTRY_FILE", tmp_path / "registry.json")
    con = sqlite3.connect(work)
    sample.seed_into(con)
    con.close()
    sample.write_pdfs(config.PDFS)
    config.REGISTRY_FILE.write_text(json.dumps(sample.registry_records()))

    import argparse

    from agent import auth
    from agent.cli import open_registry
    from agent.pipeline import run_agent
    from agent.registry import CachedRegistry

    con = db.connect()
    run_agent(con, CachedRegistry(open_registry(argparse.Namespace())))
    con.commit()
    con.close()

    monkeypatch.setattr(auth, "USERS_DB", tmp_path / "users.db")
    users = auth.connect()
    auth.add_user(users, "Asha", PASSWORD["asha"])
    auth.add_user(users, "Ravi", PASSWORD["ravi"])
    users.close()

    import review_server as rs

    monkeypatch.setattr(rs.Handler, "sessions", rs.Sessions())
    monkeypatch.setattr(rs.Handler, "checked", False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), rs.Handler)
    host = "127.0.0.1:%d" % server.server_address[1]
    monkeypatch.setattr(rs, "HOSTS", (host,))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Screen(host, work)
    server.shutdown()
    server.server_close()


class Screen:
    def __init__(self, host, work):
        self.host, self.work = host, work

    def request(self, method, path, form=None, cookie=None, host=None, origin=None):
        con = http.client.HTTPConnection(self.host, timeout=30)
        headers = {"Host": host or self.host}
        if origin:
            headers["Origin"] = origin
        if cookie:
            headers["Cookie"] = cookie
        body = urlencode(form) if form is not None else None
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        con.request(method, path, body=body, headers=headers)
        response = con.getresponse()
        text = response.read().decode("utf-8", "replace")
        con.close()
        return response, text

    def sign_in(self, user):
        response, _ = self.request("POST", "/login", {"username": user, "password": PASSWORD[user]})
        cookie = response.getheader("Set-Cookie")
        assert response.status == 303 and response.getheader("Location") == "/" and cookie
        return cookie.split(";")[0]

    def csrf(self, cookie, path="/"):
        _, text = self.request("GET", path, cookie=cookie)
        return re.search(r'name="csrf" value="([^"]+)"', text).group(1)

    def row(self, sql, *args):
        con = sqlite3.connect(self.work)
        con.row_factory = sqlite3.Row
        try:
            return con.execute(sql, args).fetchone()
        finally:
            con.close()

    def item_with_candidates(self):
        """An open item whose first candidate is an active client, so approving it is a plain link."""
        import json

        con = sqlite3.connect(self.work)
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT review_id, candidates_json FROM review_queue WHERE status = 'open' ORDER BY review_id").fetchall()
        con.close()
        return next(r["review_id"] for r in rows if (json.loads(r["candidates_json"]) or [{}])[0].get("kind") == "master_active")

    def open_item(self):
        return self.row("SELECT review_id FROM review_queue WHERE status = 'open' ORDER BY review_id")["review_id"]


def test_nothing_is_shown_without_a_sign_in(screen):
    for path in ("/", "/?show=all", "/item/1", "/pdf/1"):
        response, text = screen.request("GET", path)
        assert response.status == 303 and response.getheader("Location") == "/login", path
        assert "Review queue" not in text
    response, text = screen.request("GET", "/login")
    assert response.status == 200 and 'type="password"' in text


def test_nothing_is_decided_without_a_sign_in(screen):
    rid = screen.open_item()
    response, _ = screen.request("POST", "/item/%d/decide" % rid, {"candidate": "1", "by": "Mallory"})
    assert response.status == 303 and response.getheader("Location") == "/login"
    assert screen.row("SELECT status FROM review_queue WHERE review_id = ?", rid)["status"] == "open"


def test_a_wrong_password_gives_no_session(screen):
    response, _ = screen.request("POST", "/login", {"username": "asha", "password": "not her password"})
    assert response.status == 303 and response.getheader("Location") == "/login"
    assert response.getheader("Set-Cookie") is None
    response, _ = screen.request("GET", "/", cookie="session=made-up-token")
    assert response.status == 303


def test_the_session_cookie_is_not_readable_by_scripts_or_sent_cross_site(screen):
    response, _ = screen.request("POST", "/login", {"username": "asha", "password": PASSWORD["asha"]})
    cookie = response.getheader("Set-Cookie")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    response, text = screen.request("GET", "/", cookie=cookie.split(";")[0])
    assert response.status == 200 and "Signed in as <strong>Asha</strong>" in text
    assert response.getheader("Content-Security-Policy") and response.getheader("X-Content-Type-Options") == "nosniff"


def test_a_form_without_the_session_token_is_refused(screen):
    cookie, rid = screen.sign_in("asha"), screen.open_item()
    for form in ({"action": "reject", "note": "x"}, {"action": "reject", "note": "x", "csrf": "guessed"}):
        response, _ = screen.request("POST", "/item/%d/decide" % rid, form, cookie=cookie)
        assert response.status == 403
    assert screen.row("SELECT status FROM review_queue WHERE review_id = ?", rid)["status"] == "open"


def test_the_decision_carries_the_signed_in_name_not_a_typed_one(screen):
    cookie, rid = screen.sign_in("asha"), screen.open_item()
    form = {"action": "reject", "note": "not a client", "by": "Mallory", "csrf": screen.csrf(cookie)}
    response, _ = screen.request("POST", "/item/%d/decide" % rid, form, cookie=cookie)
    assert response.status == 303
    check = screen.row("SELECT decided_by, outcome FROM aa_human_check WHERE review_id = ?", rid)
    assert (check["decided_by"], check["outcome"]) == ("Asha", "escalated")
    assert screen.row("SELECT status FROM review_queue WHERE review_id = ?", rid)["status"] == "escalated"


def test_the_checker_must_be_a_different_signed_in_user(screen):
    asha, rid = screen.sign_in("asha"), screen.open_item()
    path = "/item/%d/decide" % rid
    screen.request("POST", path, {"action": "reject", "note": "not a client", "csrf": screen.csrf(asha)}, cookie=asha)
    # Asha confirming her own decision, even claiming to be Ravi in the form: refused
    screen.request("POST", path, {"action": "confirm", "by": "Ravi", "csrf": screen.csrf(asha)}, cookie=asha)
    assert screen.row("SELECT status FROM review_queue WHERE review_id = ?", rid)["status"] == "escalated"
    _, text = screen.request("GET", "/item/%d" % rid, cookie=asha)
    assert "a different person has to check it" in text
    # Ravi, signed in as himself: accepted
    ravi = screen.sign_in("ravi")
    screen.request("POST", path, {"action": "confirm", "csrf": screen.csrf(ravi)}, cookie=ravi)
    item = screen.row("SELECT status, resolved_by, notes FROM review_queue WHERE review_id = ?", rid)
    assert (item["status"], item["resolved_by"]) == ("rejected", "Ravi") and "decided by Asha, confirmed by Ravi" in item["notes"]


def test_signing_out_ends_the_session(screen):
    cookie = screen.sign_in("asha")
    response, _ = screen.request("POST", "/logout", {"csrf": screen.csrf(cookie)}, cookie=cookie)
    assert response.status == 303 and "Max-Age=0" in response.getheader("Set-Cookie")
    response, _ = screen.request("GET", "/", cookie=cookie)
    assert response.status == 303 and response.getheader("Location") == "/login"


def test_one_users_message_is_not_shown_to_another(screen):
    asha, ravi, rid = screen.sign_in("asha"), screen.sign_in("ravi"), screen.open_item()
    screen.request("POST", "/item/%d/decide" % rid, {"action": "reject", "csrf": screen.csrf(asha)}, cookie=asha)   # no note: a message for Asha
    _, text = screen.request("GET", "/item/%d" % rid, cookie=ravi)
    assert "A note is required" not in text
    _, text = screen.request("GET", "/item/%d" % rid, cookie=asha)
    assert "A note is required" in text


def test_another_host_name_and_an_oversized_form_are_refused(screen):
    response, _ = screen.request("GET", "/login", host="evil.example")
    assert response.status == 403
    response, _ = screen.request("POST", "/login", {"username": "asha", "password": "x" * 70000})
    assert response.status == 413


def test_a_browsers_own_form_is_accepted_and_a_cross_site_one_is_not(screen):
    form = {"username": "asha", "password": PASSWORD["asha"]}
    response, _ = screen.request("POST", "/login", form, origin="http://" + screen.host)      # what a browser sends for our form
    assert response.status == 303 and response.getheader("Location") == "/"
    for origin in ("http://evil.example", "null"):
        response, _ = screen.request("POST", "/login", form, origin=origin)
        assert response.status == 403
    # the pages must not tell the browser to hide the origin of their own forms
    response, _ = screen.request("GET", "/login")
    assert response.getheader("Referrer-Policy") == "same-origin"


def test_the_first_account_is_made_on_the_page_and_only_the_first(tmp_path, monkeypatch, screen):
    from agent import auth

    monkeypatch.setattr(auth, "USERS_DB", tmp_path / "nobody-yet.db")
    _, text = screen.request("GET", "/login")
    assert "Create the first account" in text
    form = {"username": "Meera", "password": "meera's long password", "again": "something else entirely"}
    response, _ = screen.request("POST", "/setup", form)
    assert response.getheader("Set-Cookie") is None                       # the passwords differ: no account
    form["again"] = form["password"]
    response, _ = screen.request("POST", "/setup", form)
    assert response.status == 303 and response.getheader("Location") == "/" and response.getheader("Set-Cookie")
    response, _ = screen.request("POST", "/setup", {"username": "Mallory", "password": "mallory's password", "again": "mallory's password"})
    assert response.status == 403                                         # someone exists now: no second walk-in account
    _, text = screen.request("GET", "/login")
    assert "Create the first account" not in text


def test_reviewers_are_added_and_removed_only_by_a_signed_in_user(screen):
    from agent import auth

    new = {"username": "Meera", "password": "meera's long password", "again": "meera's long password"}
    response, _ = screen.request("POST", "/users/add", new)
    assert response.status == 303 and response.getheader("Location") == "/login"
    asha = screen.sign_in("asha")
    screen.request("POST", "/users/add", dict(new, csrf=screen.csrf(asha)), cookie=asha)
    users = auth.connect()
    assert auth.verify(users, "meera", new["password"]) == "Meera"
    screen.request("POST", "/users/remove", {"username": "Asha", "csrf": screen.csrf(asha)}, cookie=asha)     # not yourself
    screen.request("POST", "/users/remove", {"username": "Meera", "csrf": screen.csrf(asha)}, cookie=asha)
    assert [r["display_name"] for r in auth.list_users(users)] == ["Asha", "Ravi"]
    users.close()


def test_status_and_help_pages_render_for_a_signed_in_user(screen):
    asha = screen.sign_in("asha")
    response, text = screen.request("GET", "/status", cookie=asha)
    assert response.status == 200 and "106 quarantined" in text and "MISMATCH" not in text
    response, text = screen.request("GET", "/help", cookie=asha)
    assert response.status == 200 and "The usual round" in text
    for path in ("/status", "/help", "/users"):
        response, _ = screen.request("GET", path)
        assert response.status == 303


def test_the_queue_shows_each_reviewer_what_is_theirs_to_decide(screen):
    asha, ravi, rid = screen.sign_in("asha"), screen.sign_in("ravi"), screen.open_item()
    link = 'href="/item/%d"' % rid
    _, text = screen.request("GET", "/", cookie=asha)
    assert link in text and "Pending maker review" in text
    _, item = screen.request("GET", "/item/%d" % rid, cookie=asha)                 # the buttons carry their own labels
    assert 'class="reject">Propose to reject</button>' in item and '<option selected>unlisted</option><option>individual</option></select>' in item
    screen.request("POST", "/item/%d/decide" % rid, {"action": "reject", "note": "not a client", "csrf": screen.csrf(asha)}, cookie=asha)

    _, mine = screen.request("GET", "/", cookie=asha)                     # no longer hers: it waits for a checker
    _, waiting = screen.request("GET", "/?show=waiting", cookie=asha)
    assert link not in mine and link in waiting
    assert "Pending checker review: maker proposes to reject" in waiting and "No: needs a checker" in waiting
    _, item = screen.request("GET", "/item/%d" % rid, cookie=asha)
    assert "Waiting for a checker" in item and 'value="confirm"' not in item and 'value="reject"' not in item     # read-only for her

    _, mine = screen.request("GET", "/", cookie=ravi)                     # it is Ravi's to check, and it says who decided
    assert link in mine and "<td>Asha</td>" in mine
    _, item = screen.request("GET", "/item/%d" % rid, cookie=ravi)
    assert 'value="confirm"' in item and 'value="return"' in item and 'value="reject"' not in item    # he checks; he does not re-decide
    screen.request("POST", "/item/%d/decide" % rid, {"action": "confirm", "csrf": screen.csrf(ravi)}, cookie=ravi)
    _, everything = screen.request("GET", "/?show=all", cookie=ravi)
    assert "Rejected, confirmed by checker" in everything and "Auto-approved by direct lookup" in everything


def test_an_approval_is_not_applied_until_a_checker_confirms_it(screen):
    asha, ravi, rid = screen.sign_in("asha"), screen.sign_in("ravi"), screen.item_with_candidates()
    path = "/item/%d/decide" % rid
    screen.request("POST", path, {"candidate": "1", "csrf": screen.csrf(asha)}, cookie=asha)
    item = screen.row("SELECT q.status, d.unresolved, d.client_id FROM review_queue q JOIN document d USING (doc_id) WHERE review_id = ?", rid)
    assert (item["status"], item["unresolved"], item["client_id"]) == ("escalated", 1, None)        # still quarantined
    _, text = screen.request("GET", "/item/%d" % rid, cookie=ravi)
    assert "Pending checker review" in text and "Check this decision" in text

    screen.request("POST", path, {"action": "confirm", "csrf": screen.csrf(ravi)}, cookie=ravi)
    item = screen.row("SELECT q.status, q.resolved_client_id, d.unresolved, d.client_id FROM review_queue q JOIN document d USING (doc_id) "
                      "WHERE review_id = ?", rid)
    assert item["status"] == "approved" and item["unresolved"] == 0 and item["client_id"] == item["resolved_client_id"]
    _, everything = screen.request("GET", "/?show=all", cookie=ravi)
    assert "Approved by checker" in everything


def test_a_checker_can_send_a_decision_back_with_a_reason(screen):
    asha, ravi, rid = screen.sign_in("asha"), screen.sign_in("ravi"), screen.item_with_candidates()
    path = "/item/%d/decide" % rid
    screen.request("POST", path, {"candidate": "1", "csrf": screen.csrf(asha)}, cookie=asha)
    screen.request("POST", path, {"action": "return", "csrf": screen.csrf(ravi)}, cookie=ravi)            # no note: refused
    assert screen.row("SELECT status FROM review_queue WHERE review_id = ?", rid)["status"] == "escalated"
    screen.request("POST", path, {"action": "return", "note": "wrong company, see the tax id", "csrf": screen.csrf(ravi)}, cookie=ravi)
    item = screen.row("SELECT q.status, d.unresolved FROM review_queue q JOIN document d USING (doc_id) WHERE review_id = ?", rid)
    assert (item["status"], item["unresolved"]) == ("open", 1)                                         # nothing was applied
    _, mine = screen.request("GET", "/", cookie=asha)                                                  # and it is back with the maker
    assert 'href="/item/%d"' % rid in mine and "Rejected by checker: back with maker" in mine
    _, text = screen.request("GET", "/item/%d" % rid, cookie=asha)
    assert "Sent back by Ravi" in text and "wrong company, see the tax id" in text and 'name="candidate"' in text


def test_a_new_client_is_not_added_over_another_clients_code(screen):
    con = sqlite3.connect(screen.work)
    con.row_factory = sqlite3.Row
    clash = con.execute(
        "SELECT q.review_id FROM review_queue q JOIN document d USING (doc_id) WHERE q.status = 'open' AND EXISTS "
        "(SELECT 1 FROM client_master m WHERE m.status = 'active' AND m.client_code <> '' AND m.client_code = d.client_code_raw) LIMIT 1").fetchone()
    con.close()
    if clash is None:
        pytest.skip("the sample data has no open document carrying an active client's code")
    asha = screen.sign_in("asha")
    form = {"action": "new", "new_client": "unlisted", "csrf": screen.csrf(asha)}
    screen.request("POST", "/item/%d/decide" % clash["review_id"], form, cookie=asha)
    assert screen.row("SELECT status FROM review_queue WHERE review_id = ?", clash["review_id"])["status"] == "open"
    _, text = screen.request("GET", "/item/%d" % clash["review_id"], cookie=asha)
    assert "already belongs to active client" in text


def test_review_status_names_the_stage():
    import json

    import review_server as rs

    def status(item_status, *rows):
        decisions = [dict({"outcome": o, "verdict": v, "choice_json": json.dumps({"decision": d}), "decided_by": "Asha"})
                     for o, v, d in rows]
        return rs.review_status({"status": item_status, "reason": "id_conflict"}, decisions)[0]

    link = "link_existing_client"
    assert status("open") == "Pending maker review"
    assert status("escalated", ("escalated", "not_checked", link)) == "Pending checker review"
    assert status("escalated", ("escalated", "disagree", link)) == "Pending checker review (checker model disagrees)"
    assert status("escalated", ("escalated", "agree", link)) == "Pending checker review (checker model agrees)"
    assert status("escalated", ("escalated", "not_checked", "reject")) == "Pending checker review: maker proposes to reject"
    assert status("open", ("escalated", "not_checked", link), ("returned_to_maker", "not_checked", link)) == "Rejected by checker: back with maker"
    assert status("approved", ("escalated", "not_checked", link), ("confirmed_by_checker", "not_checked", link)) == "Approved by checker"
    assert status("approved", ("same_as_item", "not_checked", link)) == "Approved with an identical document"
    assert status("approved") == "Approved, before the checker queue"
    assert status("rejected", ("escalated", "not_checked", "reject"), ("confirmed_by_checker", "not_checked", "reject")) == "Rejected, confirmed by checker"


def identical_groups(screen, reason):
    """Open items that say exactly the same thing (name and identifiers), for one queue reason: [[review_id, ...], ...]."""
    import json

    from agent import human_check
    from agent.facts import load_facts

    con = sqlite3.connect(screen.work)
    con.row_factory = sqlite3.Row
    groups = {}
    for q in con.execute("SELECT * FROM review_queue WHERE status = 'open' AND reason = ? ORDER BY review_id", (reason,)):
        doc = con.execute("SELECT * FROM document WHERE doc_id = ?", (q["doc_id"],)).fetchone()
        if json.loads(q["candidates_json"]):
            groups.setdefault(human_check.details(load_facts(doc)), []).append(q["review_id"])
    con.close()
    return [ids for key, ids in groups.items() if key and len(ids) > 1]


@pytest.mark.parametrize("reason, how", [("client_closed_in_master", "auto_approved"), ("name_match_only", "approved")])
def test_one_confirmed_approval_settles_the_other_documents_for_the_same_client(screen, reason, how):
    groups = identical_groups(screen, reason)
    if not groups:
        pytest.skip("the sample data has no identical documents waiting for %s" % reason)
    first, others = groups[0][0], groups[0][1:]
    asha, ravi = screen.sign_in("asha"), screen.sign_in("ravi")
    screen.request("POST", "/item/%d/decide" % first, {"candidate": "1", "csrf": screen.csrf(asha)}, cookie=asha)
    for rid in others:                                                    # the maker's decision alone settles nothing
        assert screen.row("SELECT status FROM review_queue WHERE review_id = ?", rid)["status"] == "open"
    screen.request("POST", "/item/%d/decide" % first, {"action": "confirm", "csrf": screen.csrf(ravi)}, cookie=ravi)
    client = screen.row("SELECT status, resolved_client_id FROM review_queue WHERE review_id = ?", first)
    assert client["status"] == "approved"
    for rid in others:
        item = screen.row("SELECT status, resolved_client_id FROM review_queue WHERE review_id = ?", rid)
        assert (item["status"], item["resolved_client_id"]) == (how, client["resolved_client_id"]), rid
    _, text = screen.request("GET", "/", cookie=ravi)                     # and the checker is told
    assert "other document(s)" in text
    _, status = screen.request("GET", "/status", cookie=ravi)
    assert "MISMATCH" not in status


def test_a_document_waiting_for_its_own_checker_is_not_swept_along(screen):
    groups = identical_groups(screen, "name_match_only")
    if not groups:
        pytest.skip("the sample data has no identical name-only documents")
    first, second = groups[0][0], groups[0][1]
    asha, ravi = screen.sign_in("asha"), screen.sign_in("ravi")
    screen.request("POST", "/item/%d/decide" % second, {"action": "reject", "note": "unsure", "csrf": screen.csrf(ravi)}, cookie=ravi)
    before = screen.row("SELECT count(*) AS n FROM review_queue WHERE status = 'approved'")["n"]
    screen.request("POST", "/item/%d/decide" % first, {"candidate": "1", "csrf": screen.csrf(asha)}, cookie=asha)
    screen.request("POST", "/item/%d/decide" % first, {"action": "confirm", "csrf": screen.csrf(ravi)}, cookie=ravi)
    assert screen.row("SELECT status FROM review_queue WHERE review_id = ?", second)["status"] == "escalated"
    approved = screen.row("SELECT count(*) AS n FROM review_queue WHERE status = 'approved'")["n"]
    assert approved - before == len(groups[0]) - 1                        # the group, minus the one with its own checker; nothing else

"""agent/auth.py: the review screen's users and passwords."""
import pytest

from agent import auth

GOOD = "correct horse battery"


def test_right_password_gives_the_display_name(users):
    auth.add_user(users, "Asha  Rao", GOOD)
    assert auth.verify(users, "asha rao", GOOD) == "Asha Rao"      # name is matched without case or extra spaces
    assert auth.verify(users, "ASHA RAO", GOOD) == "Asha Rao"


def test_wrong_password_and_unknown_user_are_both_refused(users):
    auth.add_user(users, "asha", GOOD)
    assert auth.verify(users, "asha", "not the password") is None
    assert auth.verify(users, "nobody", GOOD) is None
    assert auth.verify(users, "asha", "") is None


def test_short_password_or_empty_name_is_not_accepted(users):
    with pytest.raises(ValueError):
        auth.add_user(users, "asha", "short")
    with pytest.raises(ValueError):
        auth.add_user(users, "   ", GOOD)
    assert not auth.has_users(users)


def test_the_password_is_not_stored_as_text(users):
    auth.add_user(users, "asha", GOOD)
    row = users.execute("SELECT * FROM review_user").fetchone()
    assert GOOD.encode() not in bytes(row["password_hash"]) and GOOD.encode() not in bytes(row["salt"])
    auth.add_user(users, "ravi", GOOD)                              # same password, different salt, different hash
    hashes = [bytes(r[0]) for r in users.execute("SELECT password_hash FROM review_user")]
    assert hashes[0] != hashes[1]


def test_five_wrong_passwords_lock_the_account(users):
    auth.add_user(users, "asha", GOOD)
    for _ in range(auth.MAX_FAILURES):
        assert auth.verify(users, "asha", "wrong password") is None
    assert auth.verify(users, "asha", GOOD) is None                 # locked: even the right password is refused
    users.execute("UPDATE review_user SET locked_until = '2000-01-01T00:00:00+00:00'")   # the lock has run out
    assert auth.verify(users, "asha", GOOD) == "asha"


def test_a_right_password_clears_earlier_failures(users):
    auth.add_user(users, "asha", GOOD)
    for _ in range(auth.MAX_FAILURES - 1):
        auth.verify(users, "asha", "wrong password")
    assert auth.verify(users, "asha", GOOD) == "asha"
    assert users.execute("SELECT failures FROM review_user").fetchone()[0] == 0


def test_adding_again_replaces_the_password_and_removing_ends_access(users):
    auth.add_user(users, "asha", GOOD)
    auth.add_user(users, "asha", "a different password")
    assert auth.verify(users, "asha", GOOD) is None
    assert auth.verify(users, "asha", "a different password") == "asha"
    assert auth.remove_user(users, "ASHA") and not auth.remove_user(users, "asha")
    assert auth.verify(users, "asha", "a different password") is None

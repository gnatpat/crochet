"""Settings for the tests, and people to run them as. Import this before server."""
import os
import tempfile

_folder = tempfile.mkdtemp()
os.environ["CROCHET_DB"] = os.path.join(_folder, "crochet.db")
os.environ["ACCOUNTS_DB"] = os.path.join(_folder, "accounts.db")
os.environ["PUBLIC_URL"] = "http://localhost:8000"
os.environ["DEV_MODE"] = ""

PASSWORD = "a long password"


def join(accounts, name: str) -> dict:
    """Add someone, and return the headers their browser sends. The first is
    person "1", the next "2"."""
    cookie = accounts.join(accounts.invite(name).rpartition("/")[2], name, PASSWORD)
    return {"cookie": f"{accounts.cookie_name}={cookie}"}

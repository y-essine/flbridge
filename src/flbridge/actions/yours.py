"""Yours: the way in to writing your own actions."""

from __future__ import annotations

from ..commander import USER_DIR, action, new_user_action
from ._common import FL


@action("Make your own action", "Yours",
        "Writes a starter script into your actions folder: edit it, save, and it becomes a button here",
        level="beginner")
def make_your_own(fl: FL, title: str = "My idea"):
    n, t = 1, title
    while (USER_DIR / (t.lower().replace(" ", "_") + ".py")).exists():
        n += 1
        t = f"{title} {n}"
    f = new_user_action(t)
    fl.notify(f"Edit {f} and save: '{t}' shows up under Yours in the command panel.", "Your own action")
    return {"file": str(f)}

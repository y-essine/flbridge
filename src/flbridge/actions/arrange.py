"""Arrange: song structure."""

from __future__ import annotations

from ..commander import action
from ._common import FL

FORMS = {
    "pop": [("Intro", 4), ("Verse", 8), ("Pre", 4), ("Chorus", 8), ("Verse", 8), ("Pre", 4), ("Chorus", 8),
            ("Bridge", 8), ("Chorus", 8), ("Outro", 4)],
    "beat": [("Intro", 8), ("Hook", 8), ("Verse", 16), ("Hook", 8), ("Verse", 16), ("Hook", 8), ("Outro", 8)],
    "edm": [("Intro", 16), ("Build", 8), ("Drop", 16), ("Break", 16), ("Build", 8), ("Drop", 16), ("Outro", 16)],
}


@action("Song map markers", "Arrange", "Markers for a song form on the playlist: form=pop | beat | edm",
        level="beginner")
def markers(fl: FL, form: str = "beat"):
    bar, out = 1, []
    for name, n in FORMS[form]:
        fl.call("markers.add", bar=bar, name=name)
        out.append(f"{name}@{bar}")
        bar += n
    fl.say(f"{form} form, {bar - 1} bars: " + " ".join(out))
    return out


@action("Loop the pattern on the playlist", "Arrange",
        "Put the current pattern on playlist track 1 for 16 bars (edits the project file: FL saves and restarts)",
        restarts=True)
def loop_on_playlist(fl: FL, bars: int = 16):
    from .. import arrange

    pat = fl.pattern
    plen = max(1, int(fl.call("patterns.list").get(str(pat), {}).get("length", 16)) // 16)
    clips = [{"pattern": pat, "track": 1, "bar": b, "bars": plen} for b in range(1, bars + 1, plen)]
    r = arrange.place(clips)
    fl.say(f"pattern {pat} x{len(clips)} on the playlist")
    return r

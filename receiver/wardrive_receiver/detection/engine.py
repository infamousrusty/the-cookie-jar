"""Has all modules look at one upload. What one of them does wrong is not the others' loss."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from .model import Found, Upload, View
from .store import MODULES

#: So many findings of one module in one upload at the most.
MAX_FOUND = 500


@dataclass(slots=True)
class Looked:
    upload: Upload
    found: list[Found] = field(default_factory=list)
    #: For each module, how much it found, and what kind of error ended it.
    modules: dict[str, tuple[int, str]] = field(default_factory=dict)


def look(view: View) -> Looked:
    looked = Looked(view.upload)
    for module in MODULES:
        those: list[Found] = []
        error = ""
        try:
            for one in module.look(view):
                those.append(one)
                if len(those) >= MAX_FOUND:
                    break
        except sqlite3.DatabaseError:
            # The index is damaged or gone: the caller has to know, and tries again.
            raise
        except Exception as err:
            # Deliberately broad: what is looked at came from strangers, and an upload that
            # a module cannot take is not to stop the others, or to be tried for ever. What
            # it had found until then stays, or one bad row would hide all the rest.
            error = type(err).__name__
        looked.found += those
        looked.modules[module.name] = (len(those), error)
    return looked

"""Create, repair and open reusable groups of documents from the sidebar."""

import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

from . import desktop, file_sets
from .common import Problem
from .documents import Selection
from .i18n import tr
from .jobs import launch_failed
from .widgets import (
    GLib,
    alert,
    box,
    button,
    choice,
    choose_file,
    entry,
    error,
    listing,
    placeholder,
    report_errors,
    row,
    text,
)
from .workspace import task
class FileSetView:
    def __init__(self, app, show_activity):
        self.app = app
        self.show_activity = show_activity
        self.opening = set()
        self.retries = {}
        self.attempt = {}

    def edit(self, group):
        form = self.app.dialogs.form(tr("ファイルセットを編集"), width=600, height=550)
        name_entry = entry(tr("セット名"), group.name)
        form.append(name_entry)
        entries = list(group.entries)

        listing_box = listing()

        def refresh_list():
            listing_box.remove_all()
            for index, item in enumerate(entries):
                row_box = row(Path(item.path).name, item.app_name)
                self.app.program_icon(row_box, item.app_path)

                def make_reconnect(idx):
                    def reconnect():
                        old_path = entries[idx].path
                        choose_file(self.app.window, title=tr("ファイルを選択"), multiple=False, callback=lambda paths:
                            update(idx, paths[0]) if paths else None
                        )
                    return reconnect

                def update(idx, path):
                    info = inspect_file(pe(Path(path)))
                    apps = self.app.apps.recommended_or_all(info)
                    if len(apps) == 1:
                        app_rec = apps[0]
                        entries[idx] = replace(entries[idx], path=path, app_id=app_rec["id"], app_name=app_rec["name"], app_path=app_rec["path"])
                        refresh_list()
                    else:
                        # Let user pick app if needed, or default to existing if matches
                        app_rec = apps[0] if apps else {"id": entries[idx].app_id, "name": entries[idx].app_name, "path": entries[idx].app_path}
                        entries[idx] = replace(entries[idx], path=path, app_id=app_rec["id"], app_name=app_rec["name"], app_path=app_rec["path"])
                        refresh_list()

                reconnect_btn = button(tr("ファイルをえらび直す"), self.app.guard(make_reconnect(index)), compact=True)
                row_box.append(reconnect_btn)
                listing_box.append(row_box)

        refresh_list()
        form.append(listing_box)

        def save_changes():
            new_name = name_entry.get_text()
            file_sets.save(self.app.jobs, new_name, [(e.path, {"id": e.app_id, "name": e.app_name, "path": e.app_path}) for e in entries], existing=group)
            form.close()
            self.app.refresh()

        form.submit(tr("保存"), save_changes)
        form.present()

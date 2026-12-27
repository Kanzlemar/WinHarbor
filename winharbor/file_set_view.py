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

    def by_id(self, key):
        for group in file_sets.saved_sets(self.app.store):
            if group.id == key:
                self.open(group)
                return
        raise Problem(tr("このセットは削除されています。新しいセットを選んでください。"))

    def shortcut(self, group):
        folder = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP)
        if not folder or not Path(folder).is_dir():
            raise Problem(tr("デスクトップのフォルダーが見つかりません。"))
        path = desktop.export_set(self.app.store, group, folder)
        alert(self.app.window, tr("ショートカットを作成しました"),
              tr("デスクトップの「{0}」を右クリックし、必要に応じて起動を許可してください。", path.name))

    def page(self):
        groups = file_sets.saved_sets(self.app.store)
        if not groups:
            self.app.body.append(placeholder(
                tr("よく使うファイルをまとめて開く"),
                tr("ファイルごとに Windows アプリを選んで保存すると、次からは 1 回のクリックですべて開けます。"),
                "folder-documents-symbolic",
            ))
            return
        for group in groups:
            self.app.body.append(self.card(group))

    def card(self, group):
        title = text(group.name, "title-3", hexpand=True)
        launch = button(tr("まとめて開く"), self.app.guard(lambda: self.open(group)),
                        "document-open-symbolic", style="suggested-action")
        launch.set_sensitive(group.id not in self.opening)
        edit = button(tr("編集"), self.app.guard(lambda: self.edit(group)), "document-edit-symbolic", compact=True)
        delete = button(tr("削除"), self.app.guard(lambda: self.confirm_remove(group)), "user-trash-symbolic", compact=True)
        controls = box(launch, edit, horizontal=True, gap=6)
        if desktop.installed(self.app.store):
            controls.append(button(tr("デスクトップに追加"), self.app.guard(lambda: self.shortcut(group)),
                                   "user-desktop-symbolic", compact=True))
        controls.append(delete)
        heading = box(title, controls, horizontal=not self.app.split.get_collapsed(), gap=8)
        files = listing()
        for item in group.entries:
            file = row(Path(item.path).name, item.app_name)
            file.set_tooltip_text(item.path + "\n" + item.app_path)
            self.app.program_icon(file, item.app_path)
            files.append(file)
        result = box(heading, files, gap=10)
        retry = self.retries.get((group.id, group.revision))
        if retry:
            result.append(button(tr("開けなかった {0} 件を再試行", len(retry)),
                                 self.app.guard(lambda: self.open(group, retry)), "view-refresh-symbolic"))
        return result

    def review(self, group, entries, issues):
        form = self.app.dialogs.form(tr("ファイルとアプリを確認"), width=550, height=500)
        blocked = {issue.entry for issue in issues}
        remaining = tuple(item for item in entries if item not in blocked)
        changes = [issue for issue in issues if issue.changed]
        form.append(text(tr("まだファイルを開いていません。")), text(str(file_sets.ReviewRequired(issues)), selectable=True))

        def proceed(callback):
            form.close()
            callback()

        if changes:
            paths = dict.fromkeys((issue.entry.app_path, issue.changed) for issue in changes)
            for path, fingerprint in paths:
                form.append(text(f"{path}\nSHA-256  {fingerprint}", "dim-label", selectable=True))
            form.append(text(tr("信頼できる更新だけを許可してください。このセットだけに適用されます。")))

            def approve():
                task(self.app, form, tr("アプリを確認中…"),
                     lambda _: file_sets.approve_changes(self.app.jobs, group, changes),
                     lambda _: self.app.dialogs.saved(form, tr("更新を確認しました。セットを開き直してください。")))

            form.append(button(tr("表示した更新を許可"), self.app.guard(approve)))
        form.append(button(tr("セットを編集"), self.app.guard(lambda: proceed(lambda: self.edit(group)))))
        if remaining:
            form.submit(tr("開ける {0} 件だけ開く", len(remaining)), lambda: proceed(lambda: self.open(group, remaining)))

        form.present()

    def edit(self, group):
        form = self.app.dialogs.form(tr("ファイルセットを編集"), width=550, height=550)
        entries = list(group.entries)
        rows = listing()

        def populate():
            for item in entries:
                file = row(Path(item.path).name, item.app_name)
                self.app.program_icon(file, item.app_path)
                replace_btn = button(tr("ファイルを選び直す"), lambda _, current=item: choose_file(
                    form, lambda path: update_entry(current, path), multiple=False, programs=False),
                    "document-open-symbolic", compact=True)
                remove = button(tr("セットから外す"), lambda _, current=item: drop(current),
                                "user-trash-symbolic", compact=True)
                file.append(box(replace_btn, remove, horizontal=True, gap=6))
                rows.append(file)

        def update_entry(current, path):
            try:
                info = inspect_file(path)
            except Problem as exc:
                error(form, exc)
                return
            index = entries.index(current)
            entries[index] = replace(current, path=str(Path(path)))
            refresh_rows()

        def drop(current):
            if len(entries) <= 1:
                error(form, tr("セットには少なくとも 1 つのファイルが必要です。"))
                return
            entries.remove(current)
            refresh_rows()

        def refresh_rows():
            rows.remove_all()
            populate()

        populate()
        form.append(rows)
        form.append(button(tr("ファイルを追加"), self.app.guard(lambda: choose_file(
            form, lambda paths: add_files(paths), multiple=True, programs=False)), "document-new-symbolic"))

        def add_files(paths):
            for path in paths:
                try:
                    info = inspect_file(path)
                except Problem as exc:
                    error(form, exc)
                    return
                entries.append(file_sets.Entry(str(Path(path)), None, None, None))
            refresh_rows()

        def save():
            missing = [item for item in entries if item.app_id is None]
            if missing:
                error(form, tr("各ファイルを開くアプリケーションを選んでください。"))
                return
            try:
                file_sets.save(self.app.jobs, group.name, [(item.path, {"id": item.app_id, "name": item.app_name, "path": item.app_path}) for item in entries], group)
            except Problem as exc:
                error(form, exc)
                return
            form.close()
            self.app.refresh()

        form.submit(tr("保存"), save)
        form.present()

    def confirm_remove(self, group):
        dialog = self.app.dialogs.confirm(
            tr("「{0}」を削除しますか？", group.name),
            tr("ファイルやアプリは削除されません。いつでももう一度セットに追加できます。"),
            tr("削除"),
        )
        dialog.response(lambda response: self.remove(group) if response == "accept" else None)

    def remove(self, group):
        file_sets.remove(self.app.store, group)
        self.app.refresh()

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

    def open(self, group, subset=None):
        if group.id in self.opening:
            return
        stamp = (group.id, group.revision)
        token = self.attempt[group.id] = object()
        selection = replace(group, entries=tuple(e for e in group.entries if subset is None or e in subset))
        self.opening.add(group.id)
        retry = self.retries[stamp] = set()
        self.app.refresh()

        def monitor(keys):
            pending = dict(zip(keys, selection.entries))
            deadlines = {}
            warned = set()

            def check_started():
                if not self.app.window.get_visible() or self.attempt.get(group.id) is not token:
                    return GLib.SOURCE_REMOVE
                with report_errors(lambda exc: error(self.app.window, exc)):
                    for key in tuple(pending):
                        job = self.app.jobs.get(key)
                        if launch_failed(job) or job["error"]:
                            ended = job["phase"] == "failed" and job["ended"] and (
                                job["pid"] is None or job["code"] is not None)
                            if ended:
                                retry.add(pending.pop(key))
                                self.app.refresh()
                            elif job["ended"] or time.monotonic() >= deadlines.setdefault(key, time.monotonic() + 15):
                                del pending[key]
                            if key not in warned:
                                warned.add(key)
                                message = (tr("「{0}」を起動できませんでした。", job["title"]) if ended
                                           else tr("「{0}」の起動中に問題がありました", job["title"]))
                                self.app.notify(message, action=tr("ログを表示"),
                                                callback=lambda record=job: self.app.dialogs.log(record))
                        elif job["ended"] or (job["pid"] and time.monotonic() > deadlines.setdefault(key, time.monotonic() + 15)):
                            del pending[key]
                    return bool(pending)
                return GLib.SOURCE_REMOVE

            if pending:
                GLib.timeout_add_seconds(1, check_started)

        def failed(exc):
            self.opening.discard(group.id)
            if isinstance(exc, file_sets.Interrupted):
                retry.update(selection.entries[len(exc.keys):])
                monitor(exc.keys)
            self.app.refresh()
            if isinstance(exc, file_sets.ReviewRequired):
                self.review(group, selection.entries, exc.issues)
            else:
                error(self.app.window, exc)

        def started(keys):
            self.opening.discard(group.id)
            with self.app.store.transaction(write=True) as db:
                self.app.store.set_preference(db, "recent-set", group.id)
            self.app.refresh()
            self.app.notify(tr("{0} 件のファイルを開いています", len(keys)),
                            action=tr("実行状況"), callback=self.show_activity)
            monitor(keys)

        self.app.background(lambda: file_sets.open_all(self.app.jobs, selection), started, failed=failed)

    def confirm_remove(self, group):
        def remove():
            file_sets.remove(self.app.store, group)
            self.app.refresh()

        alert(self.app.window, tr("「{0}」を削除しますか？", group.name),
              tr("セットだけを削除します。ファイルとアプリは残ります。"),
              confirm=tr("削除"), action=self.app.guard(remove))
    def edit(self, group):
        form = self.app.dialogs.form(tr("セットを編集"), width=550, height=500)
        entries = list(group.entries)

        def update_entry(index, new_path):
            entries[index] = replace(entries[index], path=new_path)
            self.edit(group)  # Refresh UI

        for i, item in enumerate(entries):
            row = box(horizontal=True, gap=10)
            row.append(text(Path(item.path).name))
            btn = button(tr("選び直す"), self.app.guard(lambda i=i: self.pick_file(i, entries, update_entry)), "document-open-symbolic")
            row.append(btn)
            form.append(row)

        form.submit(tr("保存"), lambda: self.save_edited(group, entries))
        form.present()

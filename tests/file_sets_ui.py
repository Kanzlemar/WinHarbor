"""Packaged GTK file set workflow, isolated from real applications and documents."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gtk_flow import Adw, app, check, children, click, dialog, first, main, page, wait
from support import pe

from winharbor import file_sets
from winharbor.common import inspect_file


def exercise():
    files = [str(Path.home() / name) for name in ("計画.txt", "図面.pdf")]
    for path in files:
        Path(path).write_text("test")
    apps = [app.apps.add(inspect_file(pe(Path.home() / name))) for name in ("write.exe", "read.exe")]
    page("ファイルセット")
    click(app.header, "セットを作成")
    form = dialog()
    first(form, Adw.EntryRow, "セット名").set_text("週末の企画")

    def choose(parent, callback, **options):
        assert parent == form and options["multiple"] and not options["programs"]
        callback(files)

    with patch("winharbor.file_set_view.choose_file", choose):
        click(form, "ファイルを追加")
    click(form, "保存")
    check("Each file needs an explicit app", form.message.get_visible())
    choices = [item for item in children(form) if isinstance(item, Adw.ComboRow)]
    assert len(choices) == 2
    for index, picker in enumerate(choices, start=1):
        picker.set_selected(index)
    click(form, "保存")
    yield from wait(lambda: not form.get_visible(), 10)
    group, = file_sets.saved_sets(app.store)
    check("File pairs survive save", [item.app_id for item in group.entries] == [a["id"] for a in apps])
    failure = {"phase": "failed", "ended": 1, "pid": None, "title": "read", "error": "test"}
    with patch.object(app.jobs, "submit", side_effect=["a", "b"]) as submit, (
        patch.object(app.jobs, "get", return_value=failure)
    ):
        click(app.body, "まとめて開く")
        yield from wait(lambda: not app.file_sets.opening, 10)
        check("Open all routes both originals", [call.kwargs["files"].checked_paths()[0]
                                                 for call in submit.call_args_list] == files)
        yield from wait(lambda: app.last_toast and app.last_toast.get_button_label() == "ログを表示", 5)
        check("Startup failures offer the log", "read" in app.last_toast.get_title())
    # A different window can keep the same prefix busy after this process exits.
    draining = {"phase": "draining", "ended": None, "code": 1, "pid": 42, "title": "write", "error": ""}
    with patch.object(app.jobs, "submit", side_effect=["c", "d"]), patch.object(app.jobs, "get", return_value=draining):
        click(app.body, "まとめて開く")
        yield from wait(lambda: app.last_toast and "write" in app.last_toast.get_title(), 5)
        check("Early nonzero exit offers the log before Wine exits", app.last_toast.get_button_label() == "ログを表示")
        check("An unfinished child is not offered for retry", not app.file_sets.retries[(group.id, group.revision)])
        draining.update(phase="lost", ended=1, error="worker lost")
        yield 2000
        check("Losing contact cannot offer duplicate document launches", not app.file_sets.retries[(group.id, group.revision)])
    missing = Path(files[1])
    moved = missing.rename(missing.with_suffix(".moved"))
    ended = {"phase": "done", "code": 0, "pid": 42, "ended": 1, "error": ""}
    with patch.object(app.jobs, "submit", return_value="e") as submit, patch.object(app.jobs, "get", return_value=ended):
        click(app.body, "まとめて開く")
        yield from wait(lambda: not app.file_sets.opening, 10)
        check("Missing documents require review before any launch", not submit.called)
        click(dialog(), "開ける 1 件だけ開く")
        yield from wait(lambda: not app.file_sets.opening and submit.called, 10)
        check("Approved subset passes only the original available document",
              submit.call_count == 1 and submit.call_args.kwargs["files"].checked_paths()[0] == files[0])
        yield 2100
    moved.rename(missing)
    click(app.body, "編集")
    form = dialog()
    rows_in_edit = [row for row in children(form.body) if isinstance(row, Adw.ActionRow)]
    def choose_replacement(parent, callback, **options):
        callback([str(missing.with_suffix(".moved"))])
    with patch("winharbor.file_set_view.choose_file", choose_replacement):
        replace_buttons = [btn for row_item in rows_in_edit for btn in children(row_item) if btn.get_label() == "ファイルを選び直す"]
        replace_buttons[0].clicked()
    click(form, "保存")
    yield from wait(lambda: not form.get_visible(), 10)
    reconnected_group, = file_sets.saved_sets(app.store)
    check("Reconnecting first file updates its path in place and keeps order/app",
          reconnected_group.entries[0].path == str(missing.with_suffix(".moved")) and
          reconnected_group.entries[0].app_id == group.entries[0].app_id and
          len(reconnected_group.entries) == len(group.entries))
    click(app.body, "編集")
    form = dialog()
    click(form, "セットから外す")
    click(form, "保存")
    yield from wait(lambda: not form.get_visible(), 10)
    edited, = file_sets.saved_sets(app.store)
    check("Editing leaves one pair", edited.entries == group.entries[1:])
    click(app.body, "削除")
    prompt = next(window for window in app.get_windows() if isinstance(window, Adw.MessageDialog))
    prompt.response("accept")
    yield from wait(lambda: not file_sets.saved_sets(app.store), 10)
    check("Deleting the set preserves original files and apps",
          all(Path(path).read_text() == "test" for path in files) and len(app.apps.list()) == 2)


if __name__ == "__main__":
    sys.exit(main(exercise))

import sqlite3
from contextlib import closing

import pytest

from freefall.tasks import TaskStore


@pytest.mark.parametrize("kind", ["task_add", "task_activate", "task_done"])
def test_task_change_rolls_back_if_history_insert_fails(tmp_path, kind):
    path = tmp_path / "tasks.sqlite"
    with closing(TaskStore(path, session="test")) as store, closing(TaskStore(path)) as reader:
        first = store.add("first")
        second = store.add("second")
        before = reader.list()
        store.db.execute(f"""
            CREATE TRIGGER reject_history BEFORE INSERT ON history
            WHEN NEW.kind = '{kind}'
            BEGIN
                SELECT RAISE(ABORT, 'history failure');
            END
        """)

        with pytest.raises(sqlite3.IntegrityError, match="history failure"):
            if kind == "task_add":
                store.add("third", activate=True)
            elif kind == "task_activate":
                store.activate(second.id)
            else:
                store.done(first.id)

        assert store.list() == reader.list() == before
        assert not store.db.in_transaction

        store.db.execute("DROP TRIGGER reject_history")
        if kind == "task_add":
            task = store.add("third", activate=True)
        elif kind == "task_activate":
            task = store.activate(second.id)
        else:
            task = store.done(first.id)

        assert reader.get(task.id) == task
        assert reader.db.execute(
            "SELECT task_id, session, kind FROM history ORDER BY id DESC LIMIT 1"
        ).fetchone() == (task.id, "test", kind)

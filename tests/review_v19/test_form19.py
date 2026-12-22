from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from stowmesh.web import master
from tests.test_web_master import csrf, logged, step_of, wm  # noqa: F401


def test_new_tags_one_file_when_same_form_submitted_twice(wm, monkeypatch, tmp_path):
    c = logged(wm, "web_vedko", "112233")
    form = {"csrf": csrf(c), "step": step_of(c.get("/web/labels").text), "kind": "new_tags",
            "count": "3", "warehouse": str(wm.wh)}
    barrier = Barrier(2, timeout=15)
    check = master._tags_given

    def concurrent_read(*args):
        result = check(*args)
        barrier.wait()
        return result

    monkeypatch.setattr(master, "_tags_given", concurrent_read)
    monkeypatch.setattr(master, "PDF_DIR", str(tmp_path))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: c.post("/web/labels", data=form), range(2)))
    with wm.db.connect() as conn:
        assert conn.scalar("SELECT SUM(last_no-first_no+1) FROM stowmesh.tag_print") == 3
    paths = list(tmp_path.glob("*.pdf"))
    assert len(paths) == 1

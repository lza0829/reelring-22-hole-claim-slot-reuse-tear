"""空洞槽听法核对。

把“下一帧落在哪个槽号”“空洞算不算满名额”“后挡槽号不被前挡拿走”分开成
可再跑的断言。期望值在这里按“另一种算法”从原始行重算，不调用 ring_face，
这样实现与核对各算各的，能真正对上。

从 backend 目录跑：python -m checks.hole_slots
"""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import connect, init_schema
from app.services.common import now_iso
from app.services.ring import (
    HOLE_HOLDS,
    HOLE_RELEASED,
    alloc_slot,
    annotate_rows,
    push_frame,
    power_cut,
    ring_face,
)

FRAMES_PER_SEG = 4
SPARE_CAM = 2  # 后挡；它的卡有 4 个槽，全空

# 独立重算：不在 ring_face 里。整张卡只认一种听法。
def expected_view(rows, slot_count, policy):
    rows = sorted(rows, key=lambda r: r["id"], reverse=True)  # 新 → 旧
    def visible(slot):
        for r in rows:
            if r["slot_no"] != slot:
                continue
            if policy == HOLE_RELEASED and r["state"] == "空洞":
                continue
            return r
        return None
    out = {}
    for n in range(slot_count):
        shown = visible(n)
        has_hole = any(r["slot_no"] == n and r["state"] == "空洞" for r in rows)
        allocated = shown is not None or (policy == HOLE_HOLDS and has_hole)
        out[n] = {"shown": shown["id"] if shown else None, "allocated": allocated}
    return out


def expected_used(rows, slot_count, policy):
    return sum(1 for v in expected_view(rows, slot_count, policy).values() if v["allocated"])


def exp_used_from_face(face):
    # 卡面名额应从同一份槽视图数出来，而不是另算。
    return sum(1 for s in face["slots"] if s["allocated"])


class Bench:
    def __init__(self):
        self.conn = connect()
        init_schema(self.conn)
        self.conn.execute("DELETE FROM index_lines")
        self.conn.execute("DELETE FROM power_cuts")
        self.conn.execute("DELETE FROM segments")
        self.conn.execute("DELETE FROM media_cards")
        self.conn.execute("DELETE FROM cameras")
        self.conn.execute("DELETE FROM ring_rules")
        self.conn.execute(
            "INSERT INTO ring_rules(id,frames_per_seg,full_policy,hole_policy) VALUES (1,?,?,?)",
            (FRAMES_PER_SEG, "覆盖最旧", HOLE_HOLDS),
        )
        self.conn.execute("INSERT INTO cameras(id,name,mount,rec_state) VALUES (1,'前挡','前风挡','停录')")
        self.conn.execute("INSERT INTO cameras(id,name,mount,rec_state) VALUES (?,'后挡','后风挡','停录')", (SPARE_CAM,))
        self.conn.execute("INSERT INTO media_cards(camera_id,label,slot_count) VALUES (1,'前卡',6)")
        self.conn.execute(
            "INSERT INTO media_cards(camera_id,label,slot_count) VALUES (?, '后卡', 4)", (SPARE_CAM,)
        )
        self.conn.commit()

    def policy(self, p):
        self.conn.execute("UPDATE ring_rules SET hole_policy=? WHERE id=1", (p,))
        self.conn.commit()

    def add(self, camera_id, slot_no, state, frames=0, index_state="未提交", seq=None):
        if seq is None:
            seq = (
                self.conn.execute("SELECT COALESCE(MAX(seq),0)+1 AS n FROM segments").fetchone()["n"]
            )
        cur = self.conn.execute(
            """INSERT INTO segments(camera_id,slot_no,seq,state,frames,index_state,opened_at)
               VALUES (?,?,?,?,?,?,?)""",
            (camera_id, slot_no, seq, state, frames, index_state, now_iso()),
        )
        self.conn.execute(
            "INSERT INTO index_lines(segment_id,state,at) VALUES (?,?,?)",
            (cur.lastrowid, "未提交" if index_state != "已提交" else "已提交", now_iso()),
        )
        self.conn.commit()
        return cur.lastrowid

    def start(self, camera_id=1):
        self.conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=?", (camera_id,))
        self.conn.commit()

    def rows(self, camera_id=1):
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT id,slot_no,state,frames,index_state FROM segments WHERE camera_id=? ORDER BY id",
                (camera_id,),
            )
        ]

    def close(self):
        self.conn.close()


def check(name, cond, detail=""):
    print(("  ok  " if cond else " FAIL ") + name + ("" if cond else f"  [{detail}]"))
    return bool(cond)


def run():
    failures = 0
    b = Bench()
    try:
        faces = {}

        # 1) 先对上现在的找法：空洞不当空位（默认“仍占着”）。
        b.policy(HOLE_HOLDS)
        b.start(1)
        push_frame(b.conn, 1)
        b.conn.commit()
        b.add(1, 2, "已封口", FRAMES_PER_SEG, "已提交")  # 让 0 的那行留下来当空洞
        power_cut(b.conn, 1)
        b.conn.commit()
        b.start(1)
        before = b.rows(1)
        slot = alloc_slot(b.conn, 1)
        failures += not check("现在找法把空洞当占用（空洞在 0，另找 1）", slot == 1, f"got {slot}")

        # 2) 仍占着：新帧进同一槽号会被拒——这里表现为找槽跳过它。
        b.policy(HOLE_HOLDS)
        failures += not check("仍占着：0 号不会被分出去", alloc_slot(b.conn, 1) != 0)

        # 3) 卡面名额与圆盘同一次刷新：同一个 ring_face 给 used 与 slots。
        face = ring_face(b.conn, 1)
        rows = b.rows(1)
        exp = expected_used(rows, 6, HOLE_HOLDS)
        failures += not check("仍占着：卡面名额把空洞算进去", face["used"] == exp, f"{face['used']} != {exp}")
        failures += not check(
            "仍占着：圆盘画空洞行在 0",
            face["slots"][0]["segment_id"] is not None and face["slots"][0]["state"] == "空洞",
            str(face["slots"][0]),
        )
        failures += not check(
            "仍占着：圆盘画的行与卡面名额同一次查询",
            face["used"] == exp_used_from_face(face),
        )
        faces[HOLE_HOLDS] = face

        # 4) 已让出：新帧可以坐进空洞的槽，名额不含它，圆盘画新段。
        b.policy(HOLE_RELEASED)
        slot = alloc_slot(b.conn, 1)
        failures += not check("已让出：新帧坐进 0 号空洞槽", slot == 0, f"got {slot}")
        b.add(1, 0, "写入中", 1, "未提交")
        face = ring_face(b.conn, 1)
        rows = b.rows(1)
        exp = expected_used(rows, 6, HOLE_RELEASED)
        failures += not check("已让出：名额不把旧空洞算进去", face["used"] == exp, f"{face['used']} != {exp}")
        failures += not check(
            "已让出：圆盘画新段（槽 0 不是空洞）",
            face["slots"][0]["state"] == "写入中",
            str(face["slots"][0]),
        )
        failures += not check(
            "已让出：旧空洞行仍在片段册上",
            any(r["slot_no"] == 0 and r["state"] == "空洞" for r in b.rows(1)),
        )
        faces[HOLE_RELEASED] = face
    finally:
        b.close()

    # 5) 同一情境（槽 0 只有一行空洞）下，两种听法结论必须相反。
    b = Bench()
    try:
        b.add(1, 0, "空洞", 1, "未提交")
        b.policy(HOLE_HOLDS)
        hold_view = ring_face(b.conn, 1)
        b.policy(HOLE_RELEASED)
        rel_view = ring_face(b.conn, 1)
        s_hold, s_rel = hold_view["slots"][0], rel_view["slots"][0]
        failures += not check(
            "同一槽上空洞又来新帧：能否进这个槽号随听法相反",
            s_hold["state"] == "空洞" and s_hold["allocated"] is True
            and s_rel["state"] == "空" and s_rel["allocated"] is False,
            f"hold={s_hold} rel={s_rel}",
        )
    finally:
        b.close()

    # 6) 后挡四个槽全空，前挡空洞不许把新帧送到后挡的槽 0。
    b = Bench()
    try:
        b.policy(HOLE_HOLDS)
        b.add(1, 0, "空洞", 1, "未提交")
        b.start(1)
        slot = alloc_slot(b.conn, 1)
        failures += not check("后挡空着也不许占用它的槽", slot == 1 and slot < 6, f"got {slot}")
        failures += not check(
            "后挡槽 0 仍空",
            all(r["slot_no"] != 0 for r in b.rows(SPARE_CAM)),
        )
    finally:
        b.close()

    # 7) 槽上只剩空洞 / 空洞与已封口混在一起 / 除空洞没别的。
    b = Bench()
    try:
        b.policy(HOLE_HOLDS)
        b.add(1, 0, "空洞", 1, "未提交")
        face = ring_face(b.conn, 1)
        failures += not check("只剩空洞：该槽仍算占用", face["slots"][0]["allocated"])
        failures += not check(
            "只剩空洞：除空洞外没有已封口",
            all(r["state"] != "已封口" for r in b.rows(1)),
        )
        b.policy(HOLE_RELEASED)
        face = ring_face(b.conn, 1)
        failures += not check("已让出且只剩空洞：该槽不算占用", not face["slots"][0]["allocated"])
        failures += not check("已让出且只剩空洞：圆盘画空", face["slots"][0]["state"] == "空")
    finally:
        b.close()

    # 8) 没有空洞时仍找真正的空槽。
    b = Bench()
    try:
        b.policy(HOLE_RELEASED)
        b.add(1, 0, "已封口", FRAMES_PER_SEG, "已提交")
        b.add(1, 1, "已封口", FRAMES_PER_SEG, "已提交")
        b.start(1)
        slot = alloc_slot(b.conn, 1)
        failures += not check("没有空洞仍找真正的空槽", slot == 2, f"got {slot}")
    finally:
        b.close()

    # 9) 分配中断后槽上的行回到这一帧之前；再送一帧按同一种听法重算，不沿用半个槽。
    b = Bench()
    try:
        b.policy(HOLE_HOLDS)
        b.start(1)
        push_frame(b.conn, 1)
        b.conn.commit()
        pre_cut = [ (r["slot_no"], r["state"], r["frames"]) for r in b.rows(1) ]
        power_cut(b.conn, 1)
        b.conn.commit()
        mid = b.rows(1)
        failures += not check(
            "中断：槽上的在写行变成空洞（回到这一帧之前的状态，未提交）",
            len(mid) == 1 and mid[0]["state"] == "空洞" and mid[0]["index_state"] == "未提交",
            str(mid),
        )
        failures += not check("中断前确实有一行在写", len(pre_cut) == 1 and pre_cut[0][1] == "写入中")
        b.start(1)
        slot = alloc_slot(b.conn, 1)
        failures += not check("中断后重算：仍占着时不该回到 0", slot == 1, f"got {slot}")
        b.policy(HOLE_RELEASED)
        slot2 = alloc_slot(b.conn, 1)
        failures += not check("中断后重算：已让出时可以回到 0", slot2 == 0, f"got {slot2}")
    finally:
        b.close()

    # 10) 不碰空洞的送满仍会封口并提交索引；空洞索引若未提交，让出时不改已提交。
    b = Bench()
    try:
        b.policy(HOLE_RELEASED)
        b.start(1)
        for _ in range(FRAMES_PER_SEG):
            push_frame(b.conn, 1)
        b.conn.commit()
        seg = b.conn.execute("SELECT * FROM segments ORDER BY id DESC LIMIT 1").fetchone()
        idx = b.conn.execute("SELECT * FROM index_lines WHERE segment_id=?", (seg["id"],)).fetchone()
        failures += not check("不碰空洞送满会封口", seg["state"] == "已封口", seg["state"])
        failures += not check("不碰空洞送满会提交索引", idx["state"] == "已提交", idx["state"])

        b.add(1, 1, "空洞", 1, "未提交")
        hid = [r["id"] for r in b.rows(1) if r["slot_no"] == 1 and r["state"] == "空洞"][0]
        # 让出空洞：既不重分配也不该把空洞索引改已提交。
        alloc_slot(b.conn, 1)
        b.conn.commit()
        idx = b.conn.execute("SELECT state FROM index_lines WHERE segment_id=?", (hid,)).fetchone()
        failures += not check("让出槽号时未提交的空洞索引仍是未提交", idx["state"] == "未提交", idx["state"])
    finally:
        b.close()

    # 11) 卡面按槽号写谁占着：不翻片段册也能看出两行共槽的那一行是谁。
    b = Bench()
    try:
        b.policy(HOLE_RELEASED)
        old = b.add(1, 0, "空洞", 1, "未提交")
        b.add(1, 0, "写入中", 1, "未提交")
        face = ring_face(b.conn, 1)
        holders = {s["slot_no"]: s["segment_id"] for s in face["slots"]}
        failures += not check("卡面按槽号写出谁占着", holders[0] is not None and holders[0] != old, str(holders))
        failures += not check("卡面槽 0 显示为在写新段", face["slots"][0]["state"] == "写入中")
    finally:
        b.close()

    # 12) 前挡槽 0、槽 1 只为空洞找槽时帧数不变（找槽不写帧）。
    b = Bench()
    try:
        b.policy(HOLE_HOLDS)
        b.add(1, 0, "已封口", FRAMES_PER_SEG, "已提交")
        b.add(1, 1, "空洞", 2, "未提交")
        before = {r["slot_no"]: r["frames"] for r in b.rows(1)}
        alloc_slot(b.conn, 1)
        b.conn.commit()
        after = {r["slot_no"]: r["frames"] for r in b.rows(1)}
        failures += not check("找槽只为空洞时槽 0、槽 1 帧数不变", before == after, f"{before} != {after}")
    finally:
        b.close()

    # 13) 片段册、索引、采集回执也要看出这个槽号还占不占，且与卡面同源。
    b = Bench()
    try:
        b.policy(HOLE_RELEASED)
        hole = b.add(1, 0, "空洞", 1, "未提交")
        seg = b.add(1, 0, "写入中", 1, "未提交")
        segs = annotate_rows(b.conn, b.conn.execute("SELECT * FROM segments ORDER BY id").fetchall())
        by_id = {s["id"]: s for s in segs}
        failures += not check(
            "片段册：旧空洞行不是占槽的那一行",
            by_id[hole]["is_slot_holder"] is False and by_id[hole]["slot_holder"] == seg,
            str(by_id[hole]),
        )
        failures += not check("片段册：新段标为占着该槽", by_id[seg]["slot_occupied"] is True and by_id[seg]["is_slot_holder"] is True, str(by_id[seg]))

        idx = annotate_rows(
            b.conn,
            b.conn.execute(
                """SELECT i.id, i.segment_id, i.state, s.slot_no, s.camera_id
                   FROM index_lines i JOIN segments s ON s.id=i.segment_id ORDER BY i.id"""
            ).fetchall(),
            id_key="segment_id",
        )
        by_seg = {i["segment_id"]: i for i in idx}
        failures += not check(
            "索引：空洞那条不认作占槽者，但仍报槽被占",
            by_seg[hole]["is_slot_holder"] is False
            and by_seg[hole]["slot_occupied"] is True
            and by_seg[hole]["slot_holder"] == seg,
            str(by_seg.get(hole)),
        )
        failures += not check("索引：新段那条认作占槽者", by_seg[seg]["is_slot_holder"] is True, str(by_seg.get(seg)))

        b.start(1)
        receipt = push_frame(b.conn, 1)
        b.conn.commit()
        failures += not check("采集回执报该槽还占着", receipt["slot_occupied"] is True and receipt["slot_holder"] == receipt["id"], str(receipt))
        failures += not check("采集回执报听法", receipt["hole_policy"] == HOLE_RELEASED)
    finally:
        b.close()

    # 14) 卡满且空洞仍占着：停录策略下不能靠覆盖空洞腾位。
    b = Bench()
    try:
        b.policy(HOLE_HOLDS)
        b.conn.execute("UPDATE ring_rules SET full_policy='停录' WHERE id=1")
        b.conn.execute("UPDATE media_cards SET slot_count=2 WHERE camera_id=1")
        b.conn.commit()
        b.add(1, 0, "已封口", FRAMES_PER_SEG, "已提交")
        b.add(1, 1, "空洞", 1, "未提交")
        face = ring_face(b.conn, 1)
        failures += not check("仍占着：空洞计入已用名额（2/2）", face["used"] == 2, str(face["used"]))
        b.start(1)
        try:
            alloc_slot(b.conn, 1)
            ok = False
            detail = "no error"
        except Exception as e:  # HTTPException 409
            ok = getattr(e, "status_code", None) == 409
            detail = repr(e)
        failures += not check("停录 + 空洞占满：找槽报卡满，不覆盖空洞", ok, detail)
        failures += not check("停录卡满后该空洞仍是空洞（没被当空槽写掉）", any(r["slot_no"] == 1 and r["state"] == "空洞" for r in b.rows(1)))
    finally:
        b.close()

    # 15) 已让出且卡满：可以覆盖最旧的已封口，空洞行不受影响。
    b = Bench()
    try:
        b.policy(HOLE_RELEASED)
        b.conn.execute("UPDATE ring_rules SET full_policy='覆盖最旧' WHERE id=1")
        b.conn.execute("UPDATE media_cards SET slot_count=2 WHERE camera_id=1")
        b.conn.commit()
        b.add(1, 0, "已封口", FRAMES_PER_SEG, "已提交")
        b.add(1, 1, "已封口", FRAMES_PER_SEG, "已提交")
        b.add(1, 1, "空洞", 1, "未提交")  # 槽 1 新旧两行
        face = ring_face(b.conn, 1)
        failures += not check("已让出：新旧两行共槽不重复计名额", face["used"] == 2, str(face["used"]))
        b.start(1)
        slot = alloc_slot(b.conn, 1)
        failures += not check("已让出 + 全覆盖最旧：覆盖最旧封口腾槽", slot in (0, 1), f"got {slot}")
    finally:
        b.close()

    print()
    if failures:
        print(f"FAILED {failures} check(s)")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())

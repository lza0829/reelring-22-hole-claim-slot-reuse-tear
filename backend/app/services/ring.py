from __future__ import annotations
from fastapi import HTTPException
from app.services.common import now_iso, row_dict


# 空洞对新帧的两种听法，一次只听一种。
HOLE_HOLDS = "仍占着"     # 空洞还占着这个槽：不能复用，算进名额，旧行仍上圆盘
HOLE_RELEASED = "已让出"  # 空洞让出这个槽：新帧可以坐进来，旧行留册不占名额，圆盘画新段
HOLE_POLICIES = (HOLE_HOLDS, HOLE_RELEASED)


def rules(conn):
    return conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone()


def hole_policy(conn) -> str:
    p = rules(conn)["hole_policy"]
    return p if p in HOLE_POLICIES else HOLE_HOLDS


def camera(conn, camera_id: int):
    row = conn.execute("SELECT * FROM cameras WHERE id=?", (camera_id,)).fetchone()
    if not row:
        raise HTTPException(404, "机位不存在")
    return row


def card_for(conn, camera_id: int):
    row = conn.execute("SELECT * FROM media_cards WHERE camera_id=?", (camera_id,)).fetchone()
    if not row:
        raise HTTPException(404, "这台机位没有卡")
    return row


def open_segment(conn, camera_id: int):
    return conn.execute(
        "SELECT * FROM segments WHERE camera_id=? AND state='写入中' ORDER BY id DESC LIMIT 1",
        (camera_id,),
    ).fetchone()


def _next_seq(conn, camera_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq),0)+1 AS n FROM segments WHERE camera_id=?",
        (camera_id,),
    ).fetchone()
    return int(row["n"])


def _card_segments(conn, camera_id: int):
    return conn.execute(
        """SELECT * FROM segments
           WHERE camera_id=? AND state IN ('写入中','已封口','空洞')
           ORDER BY id DESC""",
        (camera_id,),
    ).fetchall()


def occupancy_by_slot(conn, camera_id: int) -> dict:
    """整张卡按槽号算：谁占着、这个槽算不算已用。

    空洞听法整张卡只有一种，找槽、圆盘、卡面名额、片段册、索引、回执都从
    这一份拿，别处不再各数各的。每个槽只挑一行占着（不会两段共占）：
      - 仍占着：挑最上面那一行，空洞也挑，算已用名额。
      - 已让出：跳过空洞，挑较新的非空洞行；旧空洞行留册不占名额。
    不往库里写“腾出/占用”的记号，全靠这一种听法现算。
    """
    card = card_for(conn, camera_id)
    policy = hole_policy(conn)
    newest = {}
    display = {}
    for s in _card_segments(conn, camera_id):
        n = int(s["slot_no"])
        if n not in newest:
            newest[n] = s
        if n not in display and (policy == HOLE_HOLDS or s["state"] != "空洞"):
            display[n] = s
    out = {}
    for n in range(int(card["slot_count"])):
        shown = display.get(n)
        hole_holds = policy == HOLE_HOLDS and n in newest and newest[n]["state"] == "空洞"
        out[n] = {
            "holder_id": shown["id"] if shown else None,
            "shown": shown,
            "newest": newest.get(n),
            "allocated": shown is not None or hole_holds,
        }
    return out


def alloc_slot(conn, camera_id: int) -> int:
    """找槽。占用就是 occupancy_by_slot 算出来的那份，空洞听法与卡面同源。"""
    card = card_for(conn, camera_id)
    rule = rules(conn)
    occ = occupancy_by_slot(conn, camera_id)
    for n in range(int(card["slot_count"])):
        if not occ[n]["allocated"]:
            return n
    # 卡满：名额按同一种听法算，空洞占了名额也不能靠覆盖它腾位。
    if rule["full_policy"] != "覆盖最旧":
        raise HTTPException(409, "卡满，按停录停下")
    oldest = conn.execute(
        "SELECT * FROM segments WHERE camera_id=? AND state='已封口' ORDER BY seq ASC LIMIT 1",
        (camera_id,),
    ).fetchone()
    if not oldest:
        raise HTTPException(409, "没有可覆盖的封口片段")
    conn.execute("UPDATE segments SET state='已覆盖', index_state='作废' WHERE id=?", (oldest["id"],))
    conn.execute(
        "UPDATE index_lines SET state='作废', at=? WHERE segment_id=? AND state='已提交'",
        (now_iso(), oldest["id"]),
    )
    return int(oldest["slot_no"])


def start_rec(conn, camera_id: int):
    camera(conn, camera_id)
    conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=?", (camera_id,))
    return row_dict(camera(conn, camera_id))


def stop_rec(conn, camera_id: int):
    camera(conn, camera_id)
    conn.execute("UPDATE cameras SET rec_state='停录' WHERE id=?", (camera_id,))
    return row_dict(camera(conn, camera_id))


def push_frame(conn, camera_id: int):
    cam = camera(conn, camera_id)
    if cam["rec_state"] != "录制中":
        raise HTTPException(409, "机位未在录制")
    rule = rules(conn)
    seg = open_segment(conn, camera_id)
    if not seg:
        # 断掉之后重来：一律按同一种听法重新找槽，不沿用断掉前开的半个槽。
        slot = alloc_slot(conn, camera_id)
        cur = conn.execute(
            """INSERT INTO segments(camera_id, slot_no, seq, state, frames, index_state, opened_at)
               VALUES (?,?,?,'写入中',0,'未提交',?)""",
            (camera_id, slot, _next_seq(conn, camera_id), now_iso()),
        )
        conn.execute(
            "INSERT INTO index_lines(segment_id, state, at) VALUES (?,?,?)",
            (cur.lastrowid, "未提交", now_iso()),
        )
        seg = conn.execute("SELECT * FROM segments WHERE id=?", (cur.lastrowid,)).fetchone()
    frames = int(seg["frames"]) + 1
    if frames >= int(rule["frames_per_seg"]):
        conn.execute(
            """UPDATE segments
               SET frames=?, state='已封口', index_state='已提交', sealed_at=?
               WHERE id=?""",
            (frames, now_iso(), seg["id"]),
        )
        conn.execute(
            "UPDATE index_lines SET state='已提交', at=? WHERE segment_id=? AND state='未提交'",
            (now_iso(), seg["id"]),
        )
    else:
        conn.execute("UPDATE segments SET frames=? WHERE id=?", (frames, seg["id"]))
    seg = conn.execute("SELECT * FROM segments WHERE id=?", (seg["id"],)).fetchone()
    out = row_dict(seg)
    # 采集回执也报这个槽号还占不占：已让出时新帧坐了旧空洞的槽，回执要说清。
    occ = occupancy_by_slot(conn, camera_id)
    o = occ.get(int(seg["slot_no"]))
    out["slot_occupied"] = bool(o and o["allocated"])
    out["slot_holder"] = o["holder_id"] if o else None
    out["hole_policy"] = hole_policy(conn)
    return out


def power_cut(conn, camera_id: int):
    camera(conn, camera_id)
    seg = open_segment(conn, camera_id)
    if seg:
        conn.execute("UPDATE segments SET state='空洞' WHERE id=?", (seg["id"],))
        # 空洞那条索引若还没提交，就让它保持未提交；掉电不是提交。
        conn.execute(
            "UPDATE index_lines SET state='未提交', at=? WHERE segment_id=? AND state='未提交'",
            (now_iso(), seg["id"]),
        )
        conn.execute("UPDATE cameras SET rec_state='停录' WHERE id=?", (camera_id,))
        result = "在写片段变成空洞，索引仍未提交"
        seg_id = seg["id"]
    else:
        result = "没有在写片段"
        seg_id = None
    cur = conn.execute(
        "INSERT INTO power_cuts(camera_id, segment_id, result, at) VALUES (?,?,?,?)",
        (camera_id, seg_id, result, now_iso()),
    )
    return row_dict(conn.execute("SELECT * FROM power_cuts WHERE id=?", (cur.lastrowid,)).fetchone())


def annotate_rows(conn, rows, id_key: str = "id") -> list:
    """给片段册/索引这类按行出的表补上“这个槽号还占不占、谁占着”。

    与找槽、圆盘、卡面同一份占用视图，不另数。id_key 指这一行的片段号字段。
    """
    cache = {}
    out = []
    for r in rows:
        d = row_dict(r)
        cid = int(d["camera_id"])
        occ = cache.get(cid)
        if occ is None:
            occ = occupancy_by_slot(conn, cid)
            cache[cid] = occ
        o = occ.get(int(d["slot_no"]))
        d["slot_occupied"] = bool(o and o["allocated"])
        d["slot_holder"] = o["holder_id"] if o else None
        d["is_slot_holder"] = bool(o and o["holder_id"] == d[id_key])
        out.append(d)
    return out


def ring_face(conn, camera_id: int):
    """圆盘与卡面名额用的是同一份槽视图，同一次查询出，保证同一次刷新。"""
    card = card_for(conn, camera_id)
    policy = hole_policy(conn)
    occ = occupancy_by_slot(conn, camera_id)
    used = 0
    slots = []
    for n in range(int(card["slot_count"])):
        o = occ[n]
        shown = o["shown"]
        if o["allocated"]:
            used += 1
        slots.append(
            {
                "slot_no": n,
                "state": shown["state"] if shown else "空",
                "seq": shown["seq"] if shown else None,
                "frames": shown["frames"] if shown else 0,
                "index_state": shown["index_state"] if shown else None,
                "segment_id": shown["id"] if shown else None,
                "allocated": o["allocated"],
                "hole_state": o["newest"]["state"] if o["newest"] else None,
            }
        )
    return {
        "camera": row_dict(camera(conn, camera_id)),
        "card": row_dict(card),
        "rules": row_dict(rules(conn)),
        "hole_policy": policy,
        "used": used,
        "slot_count": int(card["slot_count"]),
        "slots": slots,
    }

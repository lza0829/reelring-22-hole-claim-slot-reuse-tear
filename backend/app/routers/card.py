from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db
from app.services.common import row_dict
from app.services.ring import HOLE_POLICIES, ring_face
from app.services import hole_veil

router = APIRouter(tags=["卡面"])


def _panel_cards_impl():
    """卡面：每张卡按槽号写出谁占着，名额与圆盘同源（ring_face）。"""
    with db() as conn:
        cards = conn.execute(
            """SELECT m.*, c.name AS camera_name, c.rec_state
               FROM media_cards m JOIN cameras c ON c.id=m.camera_id
               ORDER BY m.id"""
        ).fetchall()
        out = []
        for m in cards:
            face = ring_face(conn, m["camera_id"])
            slot_rows = [
                {
                    "slot_no": s["slot_no"],
                    "holder": s["segment_id"],  # 槽号上是谁，不翻片段册也看得见
                    "state": s["state"],
                    "seq": s["seq"],
                    "index_state": s["index_state"],
                    "allocated": s["allocated"],
                }
                for s in face["slots"]
            ]
            sealed = sum(1 for s in slot_rows if s["state"] == "已封口")
            writing = sum(1 for s in slot_rows if s["state"] == "写入中")
            holes = sum(1 for s in slot_rows if s["state"] == "空洞")
            out.append(
                {
                    **row_dict(m),
                    "camera_name": m["camera_name"],
                    "rec_state": m["rec_state"],
                    "used": face["used"],
                    "slot_count": face["slot_count"],
                    "hole_policy": face["hole_policy"],
                    "sealed": sealed,
                    "writing": writing,
                    "holes": holes,
                    "slots": slot_rows,
                }
            )
        return out


class RuleIn(BaseModel):
    frames_per_seg: int
    full_policy: str


def _panel_rules_get_impl():
    with db() as conn:
        return row_dict(conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone())


def _panel_rules_save_impl(body: RuleIn):
    if body.frames_per_seg < 2 or body.frames_per_seg > 30:
        raise HTTPException(400, "每段帧数要在 2 到 30")
    if body.full_policy not in ("覆盖最旧", "停录"):
        raise HTTPException(400, "卡满策略只能是覆盖最旧或停录")
    with db() as conn:
        conn.execute(
            "UPDATE ring_rules SET frames_per_seg=?, full_policy=? WHERE id=1",
            (body.frames_per_seg, body.full_policy),
        )
        return row_dict(conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone())


class HoleViewIn(BaseModel):
    hole_policy: str


@router.post("/环规/空洞听法")
def save_hole_policy(body: HoleViewIn):
    """一次只听一种：整张卡空洞对新帧是仍占着还是已让出。"""
    if body.hole_policy not in HOLE_POLICIES:
        raise HTTPException(400, "空洞听法只能是仍占着或已让出")
    with db() as conn:
        conn.execute("UPDATE ring_rules SET hole_policy=? WHERE id=1", (body.hole_policy,))
        return row_dict(conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone())

@router.get("/卡面")
def cards():
    out = _panel_cards_impl()
    with db() as _sc:
        if isinstance(out, list):
            return [hole_veil.overlay_overview(x, _sc) if isinstance(x, dict) else x for x in out]
        return hole_veil.overlay_overview(out, _sc)

@router.post("/环规")
def save_rules(body: RuleIn):
    out = _panel_rules_save_impl(body)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return hole_veil.after_policy(_sc, out)

@router.get("/环规")
def get_rules():
    out = _panel_rules_get_impl()
    with db() as _sc:
        if isinstance(out, list):
            return [hole_veil.overlay_overview(x, _sc) if isinstance(x, dict) else x for x in out]
        return hole_veil.overlay_overview(out, _sc)


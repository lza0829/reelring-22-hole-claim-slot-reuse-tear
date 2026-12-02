import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Rules() {
  const [frames, setFrames] = useState(4);
  const [policy, setPolicy] = useState("覆盖最旧");
  const [holePolicy, setHolePolicy] = useState("仍占着");
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");

  useEffect(() => {
    api("/环规").then((r) => {
      setFrames(r.frames_per_seg);
      setPolicy(r.full_policy);
      setHolePolicy(r.hole_policy || "仍占着");
    }).catch((e) => setErr(e.message));
  }, []);

  const save = async () => {
    setErr("");
    setOk("");
    try {
      const r = await api("/环规", {
        method: "POST",
        body: JSON.stringify({ frames_per_seg: Number(frames), full_policy: policy }),
      });
      setOk(`已记下：每段 ${r.frames_per_seg} 帧，卡满 ${r.full_policy}`);
    } catch (e) {
      setErr(e.message);
    }
  };

  const saveHole = async () => {
    setErr("");
    setOk("");
    try {
      const r = await api("/环规/空洞听法", {
        method: "POST",
        body: JSON.stringify({ hole_policy: holePolicy }),
      });
      setHolePolicy(r.hole_policy);
      setOk(`已记下：空洞对下一帧${r.hole_policy}`);
    } catch (e) {
      setErr(e.message);
    }
  };

  return (
    <section className="sheet">
      <h2>环规</h2>
      <div className="form-line">
        <label>每段帧数 <input type="number" min="2" max="30" value={frames} onChange={(e) => setFrames(e.target.value)} /></label>
        <label>
          卡满
          <select value={policy} onChange={(e) => setPolicy(e.target.value)}>
            <option value="覆盖最旧">覆盖最旧</option>
            <option value="停录">停录</option>
          </select>
        </label>
        <button onClick={save}>保存</button>
      </div>
      <div className="form-line">
        <label>
          空洞对新帧
          <select value={holePolicy} onChange={(e) => setHolePolicy(e.target.value)}>
            <option value="仍占着">仍占着（另找槽，算名额）</option>
            <option value="已让出">已让出（可坐进去，不算名额）</option>
          </select>
        </label>
        <button onClick={saveHole}>记下听法</button>
      </div>
      <p className="muted">一次只听一种，整张卡共用：仍占着时空洞算已用名额、圆盘画空洞；已让出时空洞行留册不占名额、圆盘画新段。</p>
      {err && <p className="err">{err}</p>}
      {ok && <p>{ok}</p>}
    </section>
  );
}

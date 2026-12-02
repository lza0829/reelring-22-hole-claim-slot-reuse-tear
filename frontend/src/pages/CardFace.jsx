import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function CardFace() {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState("");
  useEffect(() => {
    api("/卡面").then(setRows).catch((e) => setErr(e.message));
  }, []);
  return (
    <section className="sheet">
      <h2>卡面</h2>
      {err && <p className="err">{err}</p>}
      <table>
        <thead>
          <tr><th>卡</th><th>机位</th><th>已用/槽数</th><th>空洞听法</th><th>已封口</th><th>在写</th><th>空洞</th><th>录制</th></tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td>{r.label}</td>
              <td>{r.camera_name}</td>
              <td className="mono">{r.used}/{r.slot_count}</td>
              <td>{r.hole_policy}</td>
              <td>{r.sealed}</td>
              <td>{r.writing}</td>
              <td>{r.holes}</td>
              <td><span className={`tag tag-${r.rec_state}`}>{r.rec_state}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.map((r) => (
        <div key={`slots-${r.id}`}>
          <h3>{r.label} 按槽号</h3>
          <table>
            <thead>
              <tr><th>槽</th><th>谁占着</th><th>片段</th><th>文件</th><th>索引</th><th>算名额</th></tr>
            </thead>
            <tbody>
              {(r.slots || []).map((s) => (
                <tr key={s.slot_no}>
                  <td className="mono">{s.slot_no}</td>
                  <td className="mono">{s.holder ?? "—"}</td>
                  <td className="mono">{s.seq ?? "—"}</td>
                  <td><span className={`tag tag-${s.state}`}>{s.state}</span></td>
                  <td>{s.index_state ? <span className={`tag tag-${s.index_state}`}>{s.index_state}</span> : "—"}</td>
                  <td>{s.allocated ? "是" : "否"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </section>
  );
}

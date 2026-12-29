// SPIKE host: what a program's externs are, over its memory. No Volute-specific tooling beyond this.
import fs from "node:fs";
export function host(write, args = []) {
  let mem, exports; const dec = new TextDecoder(), enc = new TextEncoder();
  const view = () => (mem?.buffer === exports.memory.buffer ? mem : (mem = new DataView(exports.memory.buffer)));
  const u8 = (p, n) => new Uint8Array(exports.memory.buffer, p, n);
  const span = (p) => { const v = view(); return u8(v.getUint32(p, true), v.getUint32(p + 8, true)); };
  const text = (p) => dec.decode(span(p));
  const words = (p) => { const v = view(); return new Uint32Array(exports.memory.buffer, v.getUint32(p, true), v.getUint32(p + 8, true)); };
  const put = (out, bytes, each = 1) => { const box = bytes.length ? exports.alloc_text(bytes.length) : 0; if (box) u8(box, bytes.length).set(bytes);
    const v = view(); v.setUint32(out, box, true); v.setBigUint64(out + 8, BigInt(bytes.length / each), true); v.setUint32(out + 16, box, true); };
  const f = new DataView(new ArrayBuffer(8));
  // C's `%.*g`: exact decimal expansion, ties to even (JS's toPrecision rounds ties up).
  const g = (x, p) => { if (Number.isNaN(x)) return "NaN"; if (!Number.isFinite(x)) return x < 0 ? "-Infinity" : "Infinity"; if (x === 0) return "0";
    let [m, e] = Math.abs(x).toExponential(p - 1).split("e"); e = +e;
    // The digits to spare say whether this was a tie, which only an exact expansion can.
    const long = Math.abs(x).toExponential(Math.min(100, p - 1 + 40)).split("e"); const digits = long[0].replace(".", "");
    if (+long[1] === e || true) { const rest = digits.slice(p); if (/^50*$/.test(rest)) { let kept = BigInt(digits.slice(0, p)); if (kept & 1n) kept += 1n; let t = kept.toString(); e = +long[1]; if (t.length > p) { t = t.slice(0, p); e += 1; } m = t[0] + (p > 1 ? "." + t.slice(1) : ""); } }
    const d = m.replace(".", ""); let s;
    if (e < -4 || e >= p) { let fr = d.slice(1).replace(/0+$/, ""); s = d[0] + (fr ? "." + fr : "") + "e" + (e < 0 ? "-" : "+") + String(Math.abs(e)).padStart(2, "0"); }
    else if (e >= 0) { const fr = d.slice(e + 1).replace(/0+$/, ""); s = d.slice(0, e + 1) + (fr ? "." + fr : ""); }
    else s = "0." + "0".repeat(-e - 1) + d.replace(/0+$/, "");
    return (x < 0 ? "-" : "") + s; };
  const bf16 = (x) => { if (Number.isNaN(x) || x === 0 || !Number.isFinite(x)) return x; const a = Math.abs(x); let e = Math.floor(Math.log2(a)); if (2 ** e > a) e--; if (2 ** (e + 1) <= a) e++;
    const q = 2 ** (Math.max(e, -126) - 7); let n = a / q; const fl = Math.floor(n), r = n - fl; n = r > 0.5 || (r === 0.5 && fl % 2) ? fl + 1 : fl; const y = n * q; return Math.sign(x) * (y > 3.3895313892515355e38 ? Infinity : y); };
  const result = (out, body) => { try { body(); view().setUint32(out, 0, true); } catch (e) { view().setUint32(out, 1, true); put(out + 8, enc.encode({ ENOENT: "No such file or directory", EISDIR: "Is a directory", ERR_INVALID_ARG_VALUE: "Invalid argument" }[e.code] ?? e.message)); } };
  const m1 = (n) => [[n, Math[n]], [n + "f", Math[n]]];
  const env = {
    volute_runtime__print_utf8: (p) => write(span(p)),
    volute_format_float: (out, x, p) => put(out, enc.encode(g(x, p))),
    volute_parse_f64: (p) => Number(text(p)),
    volute_runtime__argument_count: () => BigInt(args.length + 1),
    volute_runtime__argument: (out, i) => put(out, enc.encode(i ? args[Number(i) - 1] : "01_program")),
    volute_runtime__read_input: (out) => put(out, fs.readFileSync(0)),
    volute_runtime__read_file: (out, p) => result(out, () => put(out + 8, fs.readFileSync(text(p)))),
    volute_runtime__write_file: (out, p, b) => result(out, () => fs.writeFileSync(text(p), span(b))),
    ...Object.fromEntries(["exp", "log", "sin", "cos", "tanh"].flatMap(m1)), pow: Math.pow, powf: Math.pow,
    f16_round: (x) => Math.f16round(x), f16_bits: (x) => (f.setFloat16(0, x), f.getUint16(0)), f16_of_bits: (b) => (f.setUint16(0, b), f.getFloat16(0)),
    bf16_round: bf16, bf16_bits: (x) => (f.setFloat32(0, x), f.getUint16(0)), bf16_of_bits: (b) => (f.setUint16(0, b), f.setUint16(2, 0), f.getFloat32(0)),
  };
  return { env, tools: { put, text, words, enc, span }, bind: (e) => (exports = e), leaks: () => exports.live.value };
}

"""Extract embedded BTF from stock boot.img and diff C structs/enums against AOSP STG."""

import argparse
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_btf_from_boot(boot_img: Path) -> tuple[dict, dict, dict, dict]:
    data = boot_img.read_bytes()
    ksize = struct.unpack("<I", data[8:12])[0]
    hsize = struct.unpack("<I", data[20:24])[0]
    k_off = ((hsize + 4095) // 4096) * 4096
    raw = data[k_off : k_off + ksize]

    idx = raw.find(b"\x9f\xeb\x01\x00\x18\x00\x00\x00")
    if idx == -1:
        raise ValueError(f"Embedded BTF header not found in {boot_img}")
    type_off, type_len, str_off, str_len = struct.unpack("<IIII", raw[idx + 8 : idx + 24])
    btf = raw[idx : idx + 24 + str_off + str_len]
    _m, _v, _f, hdr_len, type_off, type_len, str_off, str_len = struct.unpack("<HBBIIIII", btf[:24])
    types_buf = btf[hdr_len + type_off : hdr_len + type_off + type_len]
    str_buf = btf[hdr_len + str_off : hdr_len + str_off + str_len]

    def gstr(off: int) -> str:
        if off == 0 or off >= len(str_buf):
            return ""
        end = str_buf.find(b"\x00", off)
        return str_buf[off:end].decode("utf-8", errors="replace") if end != -1 else ""

    pos, tid = 0, 1
    types, structs, enums, funcs = {}, {}, {}, {}
    while pos + 12 <= len(types_buf):
        name_off, info, sot = struct.unpack("<III", types_buf[pos : pos + 12])
        pos += 12
        kind, vlen, kflag = (info >> 24) & 0x1F, info & 0xFFFF, (info >> 31) & 1
        name = gstr(name_off)
        t = {"id": tid, "kind": kind, "name": name, "sot": sot}
        if kind == 1:
            pos += 4
        elif kind == 3:
            t["arr"] = struct.unpack("<III", types_buf[pos : pos + 12])
            pos += 12
        elif kind in (4, 5):
            members = []
            for _ in range(vlen):
                mn, mt, mo = struct.unpack("<III", types_buf[pos : pos + 12])
                pos += 12
                members.append((gstr(mn), mt, (mo & 0xFFFFFF) if kflag else mo))
            t["members"] = members
            if kind == 4 and name:
                structs[name] = t
        elif kind == 6:
            vals = []
            for _ in range(vlen):
                en, ev = struct.unpack("<Ii", types_buf[pos : pos + 8])
                pos += 8
                vals.append((gstr(en), ev))
            if name:
                enums[name] = vals
        elif kind == 12 and name:
            funcs[name] = sot
        elif kind == 13:
            params = []
            for _ in range(vlen):
                pn, pt = struct.unpack("<II", types_buf[pos : pos + 8])
                pos += 8
                params.append((gstr(pn), pt))
            t["params"] = params
        elif kind in (14, 17):
            pos += 4
        elif kind in (15, 19):
            pos += vlen * 12
        types[tid] = t
        tid += 1
    return types, structs, enums, funcs


def btf_type_name(types: dict, tid: int, depth: int = 0) -> str:
    if depth > 6 or tid == 0 or tid not in types:
        return "void" if tid == 0 else f"#{tid}"
    t = types[tid]
    k = t["kind"]
    if k in (9, 10, 11, 18):
        return btf_type_name(types, t["sot"], depth + 1)
    if k == 1:
        return t["name"]
    if k == 2:
        return btf_type_name(types, t["sot"], depth + 1) + "*"
    if k == 3:
        elem, _, nelem = t["arr"]
        return f"{btf_type_name(types, elem, depth + 1)}[{nelem}]"
    if k in (4, 7):
        return f"struct {t['name'] or '<anon>'}"
    if k == 5:
        return f"union {t['name'] or '<anon>'}"
    if k in (6, 19):
        return f"enum {t['name'] or '<anon>'}"
    if k == 8:
        return t["name"]
    if k == 13:
        return "fn()"
    return f"k{k}"


def flatten_btf(types: dict, tid: int, base: int = 0, depth: int = 0) -> list[tuple[str, int, str]]:
    if depth > 6 or tid not in types:
        return []
    res = []
    for mn, mt, bo in types[tid].get("members", []):
        ao = base + bo
        if mn == "" and mt in types and types[mt]["kind"] in (4, 5):
            res.extend(flatten_btf(types, mt, ao, depth + 1))
        else:
            res.append((mn, ao, btf_type_name(types, mt)))
    return res


def parse_stg_structs(stg_path: Path):
    text = stg_path.read_text(encoding="utf-8", errors="replace")
    block_re = re.compile(r"^([a-z_]+)\s*\{(.*?)^\}", re.M | re.S)
    nodes, structs = {}, {}
    for m in block_re.finditer(text):
        kind, body = m.group(1), m.group(2)
        idm = re.search(r"\bid:\s*0x([0-9a-fA-F]+)", body)
        if not idm:
            continue
        nid = int(idm.group(1), 16)
        nm = re.search(r'name:\s*"([^"]*)"', body)
        name = nm.group(1) if nm else ""
        if kind == "primitive":
            nodes[nid] = ("prim", name)
        elif kind == "special":
            km = re.search(r"kind:\s*(\w+)", body)
            nodes[nid] = ("spec", km.group(1) if km else "")
        elif kind == "pointer_reference":
            pm = re.search(r"pointee_type_id:\s*0x([0-9a-fA-F]+)", body)
            nodes[nid] = ("ptr", int(pm.group(1), 16) if pm else 0)
        elif kind == "qualified":
            qm = re.search(r"qualified_type_id:\s*0x([0-9a-fA-F]+)", body)
            nodes[nid] = ("qual", int(qm.group(1), 16) if qm else 0)
        elif kind == "typedef":
            rm = re.search(r"referred_type_id:\s*0x([0-9a-fA-F]+)", body)
            nodes[nid] = ("tdef", name, int(rm.group(1), 16) if rm else 0)
        elif kind == "array":
            em = re.search(r"element_type_id:\s*0x([0-9a-fA-F]+)", body)
            ne = re.search(r"number_of_elements:\s*(\d+)", body)
            nodes[nid] = ("arr", int(em.group(1), 16) if em else 0, int(ne.group(1)) if ne else 0)
        elif kind == "function":
            nodes[nid] = ("fn",)
        elif kind == "enumeration":
            nodes[nid] = ("enum", name)
        elif kind == "member":
            tm = re.search(r"\btype_id:\s*0x([0-9a-fA-F]+)", body)
            om = re.search(r"\boffset:\s*(\d+)", body)
            nodes[nid] = ("mem", name, int(tm.group(1), 16) if tm else 0, int(om.group(1)) if om else 0)
        elif kind == "struct_union":
            is_s = "kind: STRUCT" in body
            mids = [int(x, 16) for x in re.findall(r"member_id:\s*0x([0-9a-fA-F]+)", body)]
            nodes[nid] = ("struct" if is_s else "union", name, mids)
            if is_s and name and "definition {" in body:
                structs[name] = nid

    def desc(nid: int, depth: int = 0) -> str:
        if depth > 4 or nid not in nodes:
            return "?"
        n = nodes[nid]
        k = n[0]
        if k == "prim":
            return n[1]
        if k == "spec":
            return "void" if n[1] == "VOID" else n[1]
        if k == "ptr":
            return desc(n[1], depth + 1) + "*"
        if k == "qual":
            return desc(n[1], depth + 1)
        if k == "tdef":
            return n[1]
        if k == "arr":
            return f"{desc(n[1], depth + 1)}[{n[2]}]"
        if k == "fn":
            return "fn()"
        if k == "enum":
            return f"enum {n[1] or '<anon>'}"
        return f"{k} {n[1] or '<anon>'}"

    def flatten(nid: int, base: int = 0, depth: int = 0) -> list[tuple[str, int, str]]:
        if depth > 6 or nid not in nodes:
            return []
        res = []
        for mid in nodes[nid][2]:
            if mid not in nodes:
                continue
            _, mn, mt, bo = nodes[mid]
            ao = base + bo
            if mn == "" and mt in nodes and nodes[mt][0] in ("struct", "union"):
                res.extend(flatten(mt, ao, depth + 1))
            else:
                res.append((mn, ao, desc(mt)))
        return res

    return structs, flatten


def norm_arr(s: str) -> str:
    ms = re.findall(r"\[(\d+)\]", s)
    if len(ms) > 1:
        prod = 1
        for x in ms:
            prod *= int(x)
        base = re.sub(r"(\[\d+\])+", "", s)
        return f"{base}[{prod}]"
    return s


def main() -> None:
    ap = argparse.ArgumentParser(description="Diff embedded boot.img BTF structs against AOSP STG.")
    ap.add_argument("--boot", type=Path, default=ROOT / "output" / "boot.img", help="Path to stock boot.img")
    ap.add_argument("--stg", type=Path, required=True, help="Path to AOSP abi_gki_aarch64.stg")
    args = ap.parse_args()

    types, btf_structs, _enums, _funcs = load_btf_from_boot(args.boot)
    stg_structs, flatten_stg = parse_stg_structs(args.stg)
    print(f"Loaded {len(btf_structs)} BTF structs, {len(stg_structs)} STG structs")

    diffs = []
    for name in sorted(set(btf_structs) & set(stg_structs)):
        bf = flatten_btf(types, btf_structs[name]["id"])
        sf = flatten_stg(stg_structs[name])
        if len(bf) != len(sf):
            diffs.append((name, f"member_count stock={len(bf)} vs stg={len(sf)}"))
            continue
        mism = []
        for (bn, bo, bt), (sn, so, st) in zip(bf, sf):
            btn, stn = norm_arr(bt), norm_arr(st)
            if bn == sn and bo == so:
                if btn == stn or (btn.startswith("enum ") and stn.startswith("enum ")) or (btn == "int" and stn == "s32"):
                    continue
                mism.append(f"{bn}@{bo}: stock={btn} vs stg={stn}")
            else:
                mism.append(f"stock=({bn}@{bo}:{btn}) vs stg=({sn}@{so}:{stn})")
        if mism:
            diffs.append((name, mism))

    print(f"Total struct diffs: {len(diffs)}")
    for name, info in diffs:
        print(f"  struct {name:32s}: {info}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""最小的 FDT（Flattened Device Tree）讀寫工具，只用 Python 標準庫。

本機沒有 dtc／libfdt，所以自己做：dtb → 樹 → dtb，並能印出像 dts 的文字方便比對。
格式依 Devicetree Specification v0.4 第 5 章（header、memory reservation、struct、strings）。

  parse(blob)            → Fdt（含 root 節點、memreserve、boot_cpuid）
  Fdt.to_bytes()         → 重新序列化（version 17、last_comp_version 16）
  Node.find("/a/b")      → 子節點
  node_text(node)        → dts 風格文字
"""
from __future__ import annotations

import struct
import sys
from dataclasses import dataclass, field

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE = 1
FDT_END_NODE = 2
FDT_PROP = 3
FDT_NOP = 4
FDT_END = 9


class FdtError(ValueError):
    """dtb 格式錯誤。"""


@dataclass
class Node:
    name: str
    props: list[tuple[str, bytes]] = field(default_factory=list)
    children: list["Node"] = field(default_factory=list)

    def prop(self, name: str) -> bytes | None:
        for k, v in self.props:
            if k == name:
                return v
        return None

    def set_prop(self, name: str, value: bytes, after: str | None = None) -> None:
        """有就改值；沒有就加在 after 屬性後面（after 為 None 或找不到時加在最後）。"""
        for i, (k, _v) in enumerate(self.props):
            if k == name:
                self.props[i] = (name, value)
                return
        idx = len(self.props)
        if after is not None:
            for i, (k, _v) in enumerate(self.props):
                if k == after:
                    idx = i + 1
                    break
        self.props.insert(idx, (name, value))

    def del_prop(self, name: str) -> bool:
        for i, (k, _v) in enumerate(self.props):
            if k == name:
                del self.props[i]
                return True
        return False

    def child(self, name: str) -> "Node | None":
        for c in self.children:
            if c.name == name:
                return c
        return None

    def find(self, path: str) -> "Node | None":
        node: Node | None = self
        for part in [p for p in path.split("/") if p]:
            if node is None:
                return None
            node = node.child(part)
        return node

    def walk(self, prefix: str = ""):
        """依序產生 (路徑, 節點)。根節點路徑是 '/'。"""
        path = prefix + "/" + self.name if prefix not in ("", "/") else "/" + self.name
        if self.name == "" and prefix == "":
            path = "/"
        yield path, self
        for c in self.children:
            yield from c.walk(path)


@dataclass
class Fdt:
    root: Node
    memreserve: list[tuple[int, int]] = field(default_factory=list)
    boot_cpuid: int = 0

    def to_bytes(self) -> bytes:
        strings = bytearray()
        str_off: dict[str, int] = {}

        def soff(name: str) -> int:
            if name not in str_off:
                str_off[name] = len(strings)
                strings.extend(name.encode() + b"\0")
            return str_off[name]

        st = bytearray()

        def emit(node: Node) -> None:
            st.extend(struct.pack(">I", FDT_BEGIN_NODE))
            nm = node.name.encode() + b"\0"
            st.extend(nm + b"\0" * (-len(nm) % 4))
            for k, v in node.props:
                st.extend(struct.pack(">III", FDT_PROP, len(v), soff(k)))
                st.extend(v + b"\0" * (-len(v) % 4))
            for c in node.children:
                emit(c)
            st.extend(struct.pack(">I", FDT_END_NODE))

        emit(self.root)
        st.extend(struct.pack(">I", FDT_END))
        rsv = b"".join(struct.pack(">QQ", a, s) for a, s in self.memreserve) + bytes(16)
        hdr_len = 40
        off_rsv = (hdr_len + 7) & ~7
        off_struct = off_rsv + len(rsv)
        off_strings = off_struct + len(st)
        total = off_strings + len(strings)
        hdr = struct.pack(">10I", FDT_MAGIC, total, off_struct, off_strings, off_rsv,
                          17, 16, self.boot_cpuid, len(strings), len(st))
        out = bytearray(hdr) + bytes(off_rsv - hdr_len) + rsv + st + strings
        assert len(out) == total
        return bytes(out)


def parse(blob: bytes) -> Fdt:
    if len(blob) < 40:
        raise FdtError("太短，不是 dtb")
    (magic, total, off_struct, off_strings, off_rsv, version, _last_comp,
     boot_cpuid, size_strings, size_struct) = struct.unpack(">10I", blob[:40])
    if magic != FDT_MAGIC:
        raise FdtError(f"magic 不符：{magic:#x}")
    if total > len(blob):
        raise FdtError(f"totalsize {total} 超過資料長度 {len(blob)}")
    if version < 17:
        size_struct = off_strings - off_struct  # v16 沒有 size_dt_struct，用區段邊界估
    memrsv: list[tuple[int, int]] = []
    p = off_rsv
    while True:
        a, s = struct.unpack(">QQ", blob[p:p + 16])
        p += 16
        if a == 0 and s == 0:
            break
        memrsv.append((a, s))

    def string_at(off: int) -> str:
        s = off_strings + off
        e = blob.index(b"\0", s, off_strings + size_strings)
        return blob[s:e].decode()

    pos = off_struct
    stack: list[Node] = []
    root: Node | None = None
    end = off_struct + size_struct
    while pos < end:
        tok = struct.unpack(">I", blob[pos:pos + 4])[0]
        pos += 4
        if tok == FDT_BEGIN_NODE:
            e = blob.index(b"\0", pos)
            node = Node(blob[pos:e].decode())
            pos = (e + 4) & ~3
            if stack:
                stack[-1].children.append(node)
            else:
                root = node
            stack.append(node)
        elif tok == FDT_END_NODE:
            stack.pop()
        elif tok == FDT_PROP:
            ln, nameoff = struct.unpack(">II", blob[pos:pos + 8])
            pos += 8
            stack[-1].props.append((string_at(nameoff), bytes(blob[pos:pos + ln])))
            pos = (pos + ln + 3) & ~3
        elif tok == FDT_NOP:
            continue
        elif tok == FDT_END:
            break
        else:
            raise FdtError(f"未知 token {tok:#x} @ {pos - 4:#x}")
    if root is None or stack:
        raise FdtError("節點沒有正確收尾")
    return Fdt(root, memrsv, boot_cpuid)


def _printable_strings(v: bytes) -> list[str] | None:
    if not v or v[-1] != 0:
        return None
    parts = v[:-1].split(b"\0")
    if any(not p for p in parts):
        return None
    try:
        out = [p.decode("ascii") for p in parts]
    except UnicodeDecodeError:
        return None
    if all(all(32 <= ord(ch) < 127 for ch in s) for s in out):
        return out
    return None


def value_text(v: bytes) -> str:
    if not v:
        return ""
    strs = _printable_strings(v)
    if strs is not None:
        return " = " + ", ".join(f'"{s}"' for s in strs)
    if len(v) % 4 == 0 and len(v) <= 256:
        cells = struct.unpack(f">{len(v) // 4}I", v)
        return " = <" + " ".join(f"{c:#x}" for c in cells) + ">"
    if len(v) <= 64:
        return " = [" + " ".join(f"{b:02x}" for b in v) + "]"
    return f" = [{len(v)} bytes]"


def node_text(node: Node, indent: int = 0, recurse: bool = True) -> str:
    pad = "\t" * indent
    lines = [f"{pad}{node.name or '/'} {{"]
    for k, v in node.props:
        lines.append(f"{pad}\t{k}{value_text(v)};")
    if recurse:
        for c in node.children:
            lines.append(node_text(c, indent + 1))
    lines.append(f"{pad}}};")
    return "\n".join(lines)


def phandle_map(root: Node) -> dict[int, str]:
    """phandle 值 → 節點路徑。"""
    out: dict[int, str] = {}
    for path, n in root.walk():
        for key in ("phandle", "linux,phandle"):
            v = n.prop(key)
            if v is not None and len(v) == 4:
                out[struct.unpack(">I", v)[0]] = path
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2:
        print("用法：python fdt_lite.py <file.dtb> [節點路徑]")
        sys.exit(2)
    with open(sys.argv[1], "rb") as fh:
        fdt = parse(fh.read())
    target = fdt.root.find(sys.argv[2]) if len(sys.argv) > 2 else fdt.root
    if target is None:
        print("找不到節點")
        sys.exit(1)
    print(node_text(target))

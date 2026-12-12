"""零依赖读取 xlsx（stdlib 实现），供没有 openpyxl 的机器使用。"""
import zipfile, re
import xml.etree.ElementTree as ET

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _col(ref):
    m = re.match(r"([A-Z]+)", ref or "")
    if not m:
        return 0
    n = 0
    for ch in m.group(1):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def read_sheets(path):
    out = {}
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall(f"{NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rid2target = {
            r.get("Id"): r.get("Target")
            for r in rels
            if r.get("Id") and r.get("Target")
        }
        for sh in wb.find(f"{NS}sheets"):
            name = sh.get("name")
            rid = sh.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            target = (rid2target.get(rid) or "").lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            if target not in z.namelist():
                continue
            root = ET.fromstring(z.read(target))
            rows = []
            for row in root.iter(f"{NS}row"):
                cells = {}
                for c in row.findall(f"{NS}c"):
                    idx = _col(c.get("r"))
                    t = c.get("t")
                    if t == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter(f"{NS}t"))
                    else:
                        v = c.find(f"{NS}v")
                        val = v.text if v is not None else None
                        if t == "s" and val is not None:
                            val = shared[int(val)]
                    cells[idx] = val
                if cells:
                    rows.append([cells.get(i) for i in range(max(cells) + 1)])
                else:
                    rows.append([])
            out[name] = rows
    return out


def read_all(path):
    """优先用 openpyxl，缺库时回落到纯 stdlib 解析。返回 {sheet: rows}。"""
    path = str(path)
    try:
        import openpyxl
    except ImportError:
        return read_sheets(path)
    wb = openpyxl.load_workbook(path, data_only=True)
    return {n: [list(r) for r in wb[n].iter_rows(values_only=True)] for n in wb.sheetnames}

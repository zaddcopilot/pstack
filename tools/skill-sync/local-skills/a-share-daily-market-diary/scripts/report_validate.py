# -*- coding: utf-8 -*-
"""
A股市场日记 HTML 数据自动校验器（macOS / Cursor）
用法: python3 report_validate.py <报告.html>
退出码: 0=全部通过, 1=存在失败项
"""
import ast
import os
import re
import shutil
import subprocess
import sys

RED = "\033[91m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RESET = "\033[0m"


def ok(msg):
    print(f"{GREEN}[PASS]{RESET} {msg}")


def bad(msg):
    print(f"{RED}[FAIL]{RESET} {msg}")


def warn(msg):
    print(f"{YELLOW}[WARN]{RESET} {msg}")


def find_node():
    node = shutil.which("node")
    if node:
        return node
    for candidate in (
        "/opt/homebrew/bin/node",
        "/usr/local/bin/node",
    ):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def main(path):
    html = open(path, encoding="utf-8").read()
    fails = []

    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    if scripts:
        node = find_node()
        if not node:
            warn("未找到 node，跳过 JS 语法检查")
        else:
            tmp = path + ".check.js"
            open(tmp, "w", encoding="utf-8").write(scripts[-1])
            try:
                r = subprocess.run(
                    [node, "--check", tmp],
                    capture_output=True,
                    text=True,
                )
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            if r.returncode == 0:
                ok(f"JS 语法通过 ({node})")
            else:
                bad("JS 语法错误: " + (r.stderr or "")[:200])
                fails.append("js")
    else:
        warn("未找到 <script> 块")

    arrs = {}
    for m in re.finditer(r"var\s+(\w+)\s*=\s*(\[.*?\]);", html, re.S):
        try:
            arrs[m.group(1)] = ast.literal_eval(m.group(2))
        except Exception:
            arrs[m.group(1)] = None

    def get(name):
        return arrs.get(name)

    for pf in ["sh", "cyb", "kc"]:
        dates, candles, ma5, ma10, vols = (
            get(pf + "_dates"),
            get(pf + "_candles"),
            get(pf + "_ma5"),
            get(pf + "_ma10"),
            get(pf + "_vols"),
        )
        if None in (dates, candles, ma5, ma10, vols):
            bad(f"K线[{pf}] 数组缺失")
            fails.append("kline")
            continue
        lens = {
            n: len(v)
            for n, v in [
                ("dates", dates),
                ("candles", candles),
                ("ma5", ma5),
                ("ma10", ma10),
                ("vols", vols),
            ]
        }
        if len(set(lens.values())) == 1:
            ok(f"K线[{pf}] 五组等长 ({lens['dates']}根)")
        else:
            bad(f"K线[{pf}] 长度不一致: {lens}")
            fails.append("kline")
        ohlc_ok = True
        for i, c in enumerate(candles):
            if len(c) != 4:
                bad(f"K线[{pf}][{i}] 非4元组: {c}")
                fails.append("ohlc")
                ohlc_ok = False
                continue
            o, cl, lo, hi = c
            if not (lo <= min(o, cl) and hi >= max(o, cl)):
                bad(f"K线[{pf}][{i}] OHLC异常 {c}")
                fails.append("ohlc")
                ohlc_ok = False
        if ohlc_ok:
            ok(f"K线[{pf}] OHLC 合理性通过")

    for name, label in [
        ("chart-inflow", "板块流入"),
        ("chart-outflow", "板块流出"),
        ("chart-stock-inflow", "个股流入"),
        ("chart-stock-outflow", "个股流出"),
    ]:
        seg = re.search(
            r"getElementById\('" + name + r"'\)[\s\S]*?setOption\(\{([\s\S]*?)\n\}\);",
            html,
        )
        if not seg:
            warn(f"{label} TOP10 未找到")
            continue
        body = seg.group(1)
        ym = re.search(r"yAxis:\s*\{[^}]*data:\s*(\[[\s\S]*?\]),", body)
        sm = re.search(r"series:\s*\[\{type:'bar',data:\s*(\[[\s\S]*?\])", body)
        if not (ym and sm):
            warn(f"{label} TOP10 结构未解析")
            continue
        try:
            ynames = ast.literal_eval(ym.group(1))
            raw_s = sm.group(1)
            if raw_s.strip().startswith("[{"):
                sdata = [float(x) for x in re.findall(r"\{value:([\d.]+)", raw_s)]
            else:
                sdata = ast.literal_eval(raw_s)
        except Exception as e:
            bad(f"{label} TOP10 解析失败: {e}")
            fails.append("top")
            continue
        if len(ynames) != len(sdata):
            bad(f"{label} TOP10 名称({len(ynames)})与数值({len(sdata)})不等长")
            fails.append("top")
        else:
            ok(f"{label} TOP10 名称/数值等长 ({len(sdata)}项)")
        inverse = "inverse:true" in body
        nums = sdata
        if not inverse:
            if all(nums[i] <= nums[i + 1] for i in range(len(nums) - 1)):
                ok(f"{label} TOP10 排序正确 (最大在顶部 {nums[-1]})")
            else:
                bad(f"{label} TOP10 数值未升序: {nums}")
                fails.append("top")
        else:
            if all(nums[i] >= nums[i + 1] for i in range(len(nums) - 1)):
                ok(f"{label} TOP10(inverse) 排序正确 (最大在顶部 {nums[0]})")
            else:
                bad(f"{label} TOP10(inverse) 数值未降序(最大应在顶部): {nums}")
                fails.append("top")

    seg = re.search(
        r"getElementById\('chart-capital'\)[\s\S]*?series:\s*\[([\s\S]*?)\n  \]",
        html,
    )
    if seg:
        series_body = seg.group(1)
        for key, label in [
            ("name:'北向资金净流入'", "北向"),
            ("name:'主力资金净流入'", "主力"),
            ("name:'融资余额'", "融资"),
        ]:
            m = re.search(key + r"[\s\S]*?data:\s*(\[[\s\S]*?\])", series_body)
            if not m:
                warn(f"资金面[{label}] 序列未找到")
                continue
            try:
                data = ast.literal_eval(m.group(1))
            except Exception:
                warn(f"资金面[{label}] 解析失败")
                continue
            if len(data) == 7:
                ok(f"资金面[{label}] 7天长度正确: {data}")
            else:
                bad(f"资金面[{label}] 长度{len(data)}≠7: {data}")
                fails.append("fund7")

    m = re.search(r"主力资金今日净流入([\d.]+)亿", html)
    if m and "chart-capital" in html:
        v = float(m.group(1))
        seg = re.search(r"name:'主力资金净流入'[\s\S]*?data:\s*(\[[\s\S]*?\])", html)
        if seg:
            try:
                last = ast.literal_eval(seg.group(1))[-1]
            except Exception:
                last = None
            if last is not None and abs(last - v) > 0.5:
                bad(f"正文主力净流入{v}亿 vs 图表末值{last}亿 不一致")
                fails.append("cross")
            else:
                ok(f"图表vs正文 主力资金一致 ({v}亿)")

    for key, label in [("sh", "上证"), ("cyb", "创业板"), ("kc", "科创50")]:
        m = re.search(
            rf'data-wave-key="{key}"\s+data-count="(\d+)"',
            html,
        )
        if not m:
            bad(f"波浪分析[{label}] 缺少多情景结构")
            fails.append("wave_scenarios")
        elif int(m.group(1)) < 3:
            bad(f"波浪分析[{label}] 仅{m.group(1)}种情景，至少需3种")
            fails.append("wave_scenarios")
        else:
            ok(f"波浪分析[{label}] 多情景完整 ({m.group(1)}种)")

    print("-" * 50)
    if fails:
        print(f"{RED}✗ 校验未通过 ({len(fails)}类问题){RESET}")
        sys.exit(1)
    print(f"{GREEN}✓ 全部校验通过{RESET}")
    sys.exit(0)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python3 report_validate.py <报告.html>", file=sys.stderr)
        sys.exit(2)
    main(sys.argv[1])

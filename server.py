#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""元件库管理系统 - 后端服务

仅依赖 Python 标准库（http.server + sqlite3 + csv），无需安装第三方包。
安装 opencv-python-headless 后会自动启用图像前处理（可选）。

启动:
    python server.py --port 8000

视觉识别（可选，任意 OpenAI 兼容接口）:
    python server.py --ai-base-url http://127.0.0.1:11434/v1 --ai-model qwen2.5vl:7b
"""

import argparse
import base64
import csv
import io
import json
import mimetypes
import os
import queue
import re
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:  # 可选依赖：OpenCV 图像前处理
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DEFAULT_DB = BASE_DIR / "data" / "components.db"
MAX_BODY = 12 * 1024 * 1024  # 12MB，兼顾 CSV 导入与拍照上传

DB_PATH = DEFAULT_DB
IMAGE_DIR = DEFAULT_DB.parent / "images"

CSV_HEADERS = [
    "料号", "名称", "型号", "类别", "小类", "封装", "参数", "库存", "位置", "状态", "备注", "更新时间",
    "嘉立创编号", "值", "单位", "公差", "品牌", "耐性", "来源",
]

COMPONENT_FIELDS = [
    "part_no", "name", "brand", "source", "model", "category", "subcategory", "package",
    "parameters", "value", "unit", "tolerance", "ratings", "jlc_part_no",
    "quantity", "location", "status", "note",
]

STATUS_LABELS = {"registered": "待入库", "stored": "已入库"}
STATUS_INPUTS = {
    "registered": "registered",
    "stored": "stored",
    "待入库": "registered",
    "已登记": "registered",
    "未入库": "registered",
    "已入库": "stored",
}

# 导入 CSV 时兼容的表头别名
FIELD_ALIASES = {
    "part_no": ("料号", "编号", "part_no", "partno", "pn"),
    "name": ("名称", "品名", "name"),
    "brand": ("品牌", "厂家", "brand", "manufacturer", "mfr"),
    "source": ("来源", "供应商", "渠道", "source", "vendor", "supplier"),
    "model": ("型号", "model"),
    "category": ("类别", "分类", "大类", "category"),
    "subcategory": ("小类", "子类", "子分类", "subcategory", "sub_category"),
    "package": ("封装", "package", "footprint"),
    "parameters": ("参数", "规格", "parameters", "param", "spec"),
    "value": ("值", "数值", "阻值", "容值", "感值", "value"),
    "unit": ("单位", "unit"),
    "tolerance": ("公差", "精度", "tolerance", "precision"),
    "ratings": ("耐性", "耐压", "耐流", "额定", "额定参数", "ratings", "rating"),
    "jlc_part_no": ("嘉立创编号", "嘉立创", "jlc", "jlc_part_no", "lcsc", "lcsc_part_no"),
    "quantity": ("库存", "数量", "quantity", "qty", "stock"),
    "location": ("位置", "存放位置", "location", "pos"),
    "status": ("状态", "status"),
    "note": ("备注", "note", "remark", "comment"),
}
ALIAS_LOOKUP = {alias.lower(): field for field, aliases in FIELD_ALIASES.items() for alias in aliases}

COMPONENTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS components (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    part_no     TEXT    NOT NULL DEFAULT '',
    name        TEXT    NOT NULL DEFAULT '',
    brand       TEXT    NOT NULL DEFAULT '',
    source      TEXT    NOT NULL DEFAULT '',
    model       TEXT    NOT NULL DEFAULT '',
    category    TEXT    NOT NULL DEFAULT '',
    subcategory TEXT    NOT NULL DEFAULT '',
    package     TEXT    NOT NULL DEFAULT '',
    parameters  TEXT    NOT NULL DEFAULT '',
    value       TEXT    NOT NULL DEFAULT '',
    unit        TEXT    NOT NULL DEFAULT '',
    tolerance   TEXT    NOT NULL DEFAULT '',
    ratings     TEXT    NOT NULL DEFAULT '',
    jlc_part_no TEXT    NOT NULL DEFAULT '',
    quantity    INTEGER,
    location    TEXT    NOT NULL DEFAULT '',
    status      TEXT    NOT NULL DEFAULT 'registered',
    note        TEXT    NOT NULL DEFAULT '',
    image       TEXT    NOT NULL DEFAULT '',
    reviewed    INTEGER NOT NULL DEFAULT 1,
    merge_target_id INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);
"""

COMPONENTS_COLUMNS = (
    "id, part_no, name, brand, source, model, category, subcategory, package, parameters, value, unit, tolerance, ratings, "
    "jlc_part_no, quantity, location, status, note, image, reviewed, merge_target_id, created_at, updated_at"
)

SCHEMA = COMPONENTS_TABLE_SQL + """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS options (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    value      TEXT NOT NULL,
    parent     TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(kind, value, parent)
);
"""

# 可维护的下拉选项类型（与新增/编辑表单对应）
OPTION_KINDS = ("category", "subcategory", "package", "unit", "tolerance", "ratings")
OPTION_LABELS = {
    "category": "大类",
    "subcategory": "小类",
    "package": "封装",
    "unit": "单位",
    "tolerance": "精度",
    "ratings": "耐性",
}

# 大类 → 小类（小类可空；同一小类只归属于一个大类）
CATEGORY_TREE = {
    "电阻": ["可调电阻", "排阻"],
    "电容": ["陶瓷电容", "铝电解电容", "钽电容", "聚合物钽电容", "安规电容"],
    "电感": ["磁珠"],
    "二极管": ["肖特基", "整流", "稳压", "开关", "TVS", "发光"],
    "三极管": ["NPN", "PNP"],
    "MOS管": ["N沟道", "P沟道"],
    "IGBT": [],
    "集成电路": [
        "MCU", "电源管理", "开关电源", "电池管理", "电源保护", "运放",
        "协议芯片", "栅极驱动", "电机驱动", "隔离器件", "电平转换", "隔离电源模块",
    ],
    "晶振": [],
    "保险丝": ["一次性", "自恢复"],
    "开关与连接器": ["开关", "接头", "USB", "继电器", "跳线帽"],
    "传感器": [],
    "开发板": [],
    "其他": [],
}

DEFAULT_OPTIONS = {
    "category": list(CATEGORY_TREE.keys()),
    "subcategory": CATEGORY_TREE,
    "package": [
        "0201", "0402", "0603", "0612", "0805", "1008", "1206", "1210", "1608", "1808", "1812", "2010", "2512",
        "SOT-23", "SOT-23-5", "SOT-23-6", "SOT-23-8", "SOT-89", "SOT-223", "SOT-363", "SOT-523", "SC-70-6",
        "SOD-123", "SOD-323", "SOD-523", "SMA", "SMB", "SMC", "DO-214AC", "DO-216AA", "D2PAK",
        "TO-220", "TO-252", "TO-263", "TO-277",
        "SOP-4", "SOP-8", "SOP-16", "SOIC-8", "SOIC-14", "SOIC-16", "SOIC-20-300mil",
        "ESOP-8", "HTSSOP-20", "TSSOP-14", "TSSOP-20", "MSOP-10", "VSSOP-10",
        "QFN-16", "QFN-24", "QFN-32", "DFN-8", "PDFN-8",
        "TQFP-100", "LQFP-48", "LQFP-64", "LQFP-100", "LQFP-144", "DIP-8", "SIP",
        "2520-4p", "3225-4p",
        "CASE-A-3216", "CASE-D-7343", "CASE-X-7343",
        "插件", "直插", "弯插", "贴片", "其它",
    ],
    "unit": ["Ω", "F", "H", "V", "A", "W"],
    "tolerance": ["0.1%", "0.5%", "1%", "2%", "5%", "10%", "20%"],
    "ratings": [
        "10V", "16V", "25V", "35V", "50V", "100V",
        "500mA", "1A", "2A", "3A", "5A",
        "1/8W", "1/4W", "1/2W", "1W", "2W",
    ],
}

# 旧的单级类别 / 常见手写类别 → (大类, 小类)
CATEGORY_ALIASES = {
    "陶瓷电容": ("电容", "陶瓷电容"),
    "铝电解电容": ("电容", "铝电解电容"),
    "钽电容": ("电容", "钽电容"),
    "聚合物钽电容": ("电容", "聚合物钽电容"),
    "安规电容": ("电容", "安规电容"),
    "可调电阻": ("电阻", "可调电阻"),
    "排阻": ("电阻", "排阻"),
    "磁珠": ("电感", "磁珠"),
    "肖特基二极管": ("二极管", "肖特基"),
    "整流二极管": ("二极管", "整流"),
    "稳压二极管": ("二极管", "稳压"),
    "齐纳二极管": ("二极管", "稳压"),
    "开关二极管": ("二极管", "开关"),
    "TVS": ("二极管", "TVS"),
    "TVS管": ("二极管", "TVS"),
    "发光二极管": ("二极管", "发光"),
    "LED": ("二极管", "发光"),
    "NPN": ("三极管", "NPN"),
    "PNP": ("三极管", "PNP"),
    "NMOS": ("MOS管", "N沟道"),
    "PMOS": ("MOS管", "P沟道"),
    "MCU": ("集成电路", "MCU"),
    "LDO": ("集成电路", "电源管理"),
    "电源芯片": ("集成电路", "电源管理"),
    "开关电源": ("集成电路", "开关电源"),
    "电池管理": ("集成电路", "电池管理"),
    "电池管理、电源保护": ("集成电路", "电源管理"),
    "电源保护": ("集成电路", "电源保护"),
    "运放": ("集成电路", "运放"),
    "光耦隔离": ("集成电路", "隔离器件"),
    "电机驱动": ("集成电路", "电机驱动"),
    "栅极驱动器": ("集成电路", "栅极驱动"),
    "隔离电源模块": ("集成电路", "隔离电源模块"),
    "电平转换器": ("集成电路", "电平转换"),
    "一次性保险丝": ("保险丝", "一次性"),
    "自恢复保险丝": ("保险丝", "自恢复"),
    "开关": ("开关与连接器", "开关"),
    "接头": ("开关与连接器", "接头"),
    "连接器": ("开关与连接器", ""),
    "USB": ("开关与连接器", "USB"),
    "继电器": ("开关与连接器", "继电器"),
    "跳线帽": ("开关与连接器", "跳线帽"),
    # 历史表格里的大类 / 近似叫法
    "电阻": ("电阻", ""),
    "电容": ("电容", ""),
    "电感": ("电感", ""),
    "二极管": ("二极管", ""),
    "三极管": ("三极管", ""),
    "MOS管": ("MOS管", ""),
    "集成电路": ("集成电路", ""),
    "晶振": ("晶振", ""),
    "保险丝": ("保险丝", ""),
    "传感器": ("传感器", ""),
    "开发板": ("开发板", ""),
    "IGBT": ("IGBT", ""),
    "其他": ("其他", ""),
    "开关与连接器": ("开关与连接器", ""),
    "铝电解、钽电容": ("电容", ""),
    "电感/磁珠": ("电感", ""),
    "其他二极管": ("二极管", ""),
    "一般二极管": ("二极管", ""),
    "MOSFET": ("MOS管", ""),
    "MOS/iGBT": ("MOS管", ""),
    "协议芯片": ("集成电路", "协议芯片"),
    "栅极、电机驱动器": ("集成电路", ""),
    "隔离器件": ("集成电路", "隔离器件"),
    "线": ("开关与连接器", ""),
}


def split_category(value):
    """把 '电容-陶瓷电容' 或旧的单级类别拆成 (大类, 小类)。"""
    text = str(value or "").strip()
    if not text:
        return "", ""
    if text in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[text]
    if "-" in text:
        major, sub = text.split("-", 1)
        major, sub = major.strip(), sub.strip()
        if major and sub:
            return major, sub
    return text, ""


def map_category(value):
    return split_category(value)[0]


def map_subcategory(value):
    return split_category(value)[1]


# 长轮询：写操作提交后唤醒等待中的小电脑
VERSION_COND = threading.Condition()

# 视觉模型配置（OpenAI 兼容接口，如 Ollama / LM Studio / 云端 API）
AI_BASE_URL = os.environ.get("COMPONENT_AI_BASE_URL", "").strip().rstrip("/")
AI_MODEL = os.environ.get("COMPONENT_AI_MODEL", "").strip()
AI_API_KEY = os.environ.get("COMPONENT_AI_API_KEY", "").strip()
AI_TIMEOUT = float(os.environ.get("COMPONENT_AI_TIMEOUT", "120") or 120)
AI_PREPROCESS = os.environ.get("COMPONENT_AI_PREPROCESS", "1") != "0"

AI_SYSTEM_PROMPT = """你是电子元件入库助手。照片通常是被测元件袋的标签、元件包装或料盘，标签有打印的，也有手写并带有勾选框的。
请提取元件信息，只输出 JSON，不要输出解释或 Markdown 代码块。

输出格式:
{"items":[{"part_no":"","name":"","brand":"","model":"","category":"","subcategory":"","package":"","value":"","unit":"","tolerance":"","ratings":"","parameters":"","jlc_part_no":"","quantity":null,"note":""}]}

通用规则:
1. 每个不同的元件标签输出一条；同一标签的正反面、同一料的多袋只输出一条。
2. 可能收到两张图：第一张是二值化扫描件，用于核对印刷文字；第二张是彩色拉正图，保留真实笔迹和颜色。手写数字、字母和勾选标记一律以彩色图为准，二值化可能丢失或变形笔画。
3. 照片中的文字可能是横向、竖向或倒置的，请按实际方向阅读。
4. 只填写照片中清晰可见、可可靠推断的信息。缺失、遮挡、模糊或不确定的字段一律留空（quantity 用 null 或省略），绝对不要猜测或编造。
5. 手写标签上的勾选框、圈选、下划线：只采用被勾选/圈中/下划线标记的选项；多个选项都没标记时留空，并在 note 说明候选值。note 中说明为未标记或不确定的选项，对应字段必须留空，不能按经验推断。

字段规则:
- part_no（料号）按以下优先级提取：
  1) 标签明确写有「料号」「物料编码」「物料编号」「编码」「P/N」时，取对应值。
  2) 标签上单独出现的内部编码，如 3114-B-C01-004、R19-3-51、A-67-01-05，按料号处理，填入 part_no，不要只写进备注，也不要把它当成库位。
     只有标签明确标注「库位」「柜号」「存放位置」「位置」时，这类编码才作为位置候选写入 note。
  3) 如果以上都没有，part_no 留空。不要生成 AUTO- 开头的占位料号，也不要用嘉立创编号代替料号。
- jlc_part_no: 嘉立创编号，格式为字母 C 开头加至少 4 位数字，如 C88224、C25804。必须单独成串，不能把 3114-B-C01-004 里的 C01 当成嘉立创编号；没有就留空。
- name: 电阻统一写「电阻」，电容统一写「电容」，电感统一写「电感」，不要保留“贴片电阻”“高精度电阻”“合金电阻”等细分名称。除这三种以外，只要标签上有型号，一律用型号作为 name（如肖特基二极管 SS54 → name 为 SS54、大类为 二极管、小类为 肖特基；不要用“肖特基二极管”当名称）；没有型号时才使用标签上印的名称。
- brand: 品牌/厂家，如 TOSHIBA、厚声、欧贝顿、优信；没有明确品牌就留空。品牌只填这里，不要重复写进 note。
- model: 标签上的「型号」「规格型号」「标识」。只保留可识别的器件型号，括号里的包装/订货后缀可以去掉并写入 note，例如 TB6612FNG(O,C,8,EL 记为 TB6612FNG。不要把封装、批次、数量写进型号。型号会用于生成名称，最终不单独保留。
- category: 只填大类，如 电阻/电容/电感/二极管/三极管/MOS管/IGBT/集成电路/晶振/保险丝/开关与连接器/传感器/开发板/其他。不要写成“电容-陶瓷电容”这种组合。
- subcategory: 大类下的小类，如 电容 → 陶瓷电容/铝电解电容/钽电容；二极管 → 肖特基/整流/稳压/开关/TVS/发光；三极管 → NPN/PNP；MOS管 → N沟道/P沟道；集成电路 → MCU/电源管理/开关电源/电池管理/电源保护/运放/协议芯片/栅极驱动/电机驱动/隔离器件/电平转换/隔离电源模块；保险丝 → 一次性/自恢复；开关与连接器 → 开关/接头/USB/继电器/跳线帽。无法判断就留空，不要编造。小类必须属于所填大类。
- package: 封装，统一写成常见规格，如 0201/0402/0603/0805/1206/1210/1812/2512、SOT-23、SOT-23-5、SOT-23-6、SOD-323、SOP-8、SOIC-8、TSSOP-20、QFN-32、LQFP-48、TO-220、TO-252、SMA/SMB/SMC、3225-4p、CASE-D-7343、插件、贴片。去掉“贴片/封装”等中文前缀和多余空格；能规范到具体型号就规范。手写标签的多个封装选项，只有明确圈选/勾选/划线时才填写；没有标记就留空。
- value / unit / tolerance: 只有电阻、电容、电感填写这三项，并把阻值、容值、感值拆开：
  - 电阻 56.2K 1% → value="56.2K", unit="Ω", tolerance="1%"
  - 电阻 10kΩ ±5% → value="10k", unit="Ω", tolerance="5%"（公差不要带 ± / +- 前缀，统一写成 5% 这种形式，并优先使用选项列表中的值）
  - 电容 100nF 50V → value="100n", unit="F", tolerance="", 50V 写入 ratings
  - 电感 4.7uH → value="4.7u", unit="H"
  - 4R7 → value="4R7", unit="Ω"；2N2 → value="2N2", unit="F"
  - 二极管、三极管、集成电路及其它元件：value、unit、tolerance 一律留空；即使标签上出现百分比，也不要填进 tolerance。
- ratings: 耐性/额定参数，尽量填写该类别必须关注的指标：
  - 电容：耐压，如 50V、16V、100V
  - 电感：耐流，如 1A、500mA、3A
  - 电阻：功率，如 1/4W、1/8W、2W
  - 二极管：反向耐压/额定电流，如 40V、3A
  - 其它类别有明确额定值也填入
  多个值用空格或斜杠分隔（如 40V 3A）；没有耐性概念的留空。
- parameters: 只放其余规格，如介质、温漂、精度等级以外的特性、工作温度；不要重复 value/unit/tolerance/ratings。
- quantity: 只有标签明确写出数量时才填整数（如 QTY:3个、数量:5、100 PCS）；标签主规格行（如 0603 60.4R 1%）下方或旁边单独出现的 100、500、1000 等整数，通常代表本袋数量，可以填入。不要使用日期、条码、阻值系列列表里的数字，也不要默认填 1 或自行估算。
- note: 批次号、生产日期、来源（如优信、立创）、勾选情况、模糊或相互矛盾之处。品牌已经填在 brand，不要再重复；也不要把料号、嘉立创编号、阻值/容值等已经填进专用字段的内容重复写进备注。

示例（仅示意字段格式）: 标签上有 3114-B-C01-004、TB6612FNG、C88224、SSOP-24-208mil、QTY:3个
→ part_no="3114-B-C01-004", name="TB6612FNG", model="TB6612FNG", jlc_part_no="C88224", package="SSOP-24-208mil", quantity=3。

示例: 标签上有 肖特基二极管 SS54、SMA、40V 3A
→ name="SS54", model="SS54", category="二极管", subcategory="肖特基", package="SMA", ratings="40V 3A"。

如果一张照片里有多袋不同元件，分别列出。没有识别到任何元件时返回 {"items":[]}。"""


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


# 多线程写并发：单进程内串行化事务，避免 WAL 下读后写升级导致的 database is locked
# 以及并发自增版本号、合并数量重复累加等问题。
DB_LOCK = threading.RLock()


@contextmanager
def db():
    with DB_LOCK:
        conn = connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def create_component_indexes(conn):
    # 料号允许为空；仅对非空料号保持唯一
    conn.execute("DROP INDEX IF EXISTS idx_components_part_no")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_components_part_no "
        "ON components(part_no) WHERE part_no <> ''"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_components_category ON components(category)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_components_status ON components(status)")


def rebuild_components_table(conn):
    """旧库重建：允许料号为空、数量为空，并补充新列。"""
    conn.execute("ALTER TABLE components RENAME TO components_old")
    conn.execute(COMPONENTS_TABLE_SQL.replace("IF NOT EXISTS ", ""))
    conn.execute(
        "INSERT INTO components (%s) SELECT %s FROM components_old" % (COMPONENTS_COLUMNS, COMPONENTS_COLUMNS)
    )
    conn.execute("DROP TABLE components_old")


def init_db(path):
    global DB_PATH, IMAGE_DIR
    DB_PATH = Path(path).resolve()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    IMAGE_DIR = DB_PATH.parent / "images"
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(SCHEMA)
        ensure_options_schema(conn)
        info = {row["name"]: row for row in conn.execute("PRAGMA table_info(components)")}
        # 旧版本数据库迁移：补充 status 列
        if "status" not in info:
            conn.execute("ALTER TABLE components ADD COLUMN status TEXT NOT NULL DEFAULT 'registered'")
            conn.execute("UPDATE components SET status = 'stored' WHERE location <> ''")
        # 旧版本数据库迁移：补充原图文件名
        if "image" not in info:
            conn.execute("ALTER TABLE components ADD COLUMN image TEXT NOT NULL DEFAULT ''")
        # 旧版本数据库迁移：补充人工确认标记
        if "reviewed" not in info:
            conn.execute("ALTER TABLE components ADD COLUMN reviewed INTEGER NOT NULL DEFAULT 1")
        # 旧版本数据库迁移：补充结构化参数、品牌和嘉立创编号
        for column in ("value", "unit", "tolerance", "ratings", "jlc_part_no", "brand", "source", "subcategory"):
            if column not in info:
                conn.execute(
                    "ALTER TABLE components ADD COLUMN %s TEXT NOT NULL DEFAULT ''" % column
                )
        if "merge_target_id" not in info:
            conn.execute("ALTER TABLE components ADD COLUMN merge_target_id INTEGER NOT NULL DEFAULT 0")
        # 旧库重建：料号允许为空，数量允许为空
        needs_rebuild = info["part_no"]["notnull"] or (
            info.get("quantity") is not None and info["quantity"]["notnull"]
        )
        if needs_rebuild:
            rebuild_components_table(conn)
        # AUTO- 只是旧版的占位料号，迁移时清空
        conn.execute("UPDATE components SET part_no = '' WHERE part_no LIKE 'AUTO-%'")
        # 名称和型号合并：型号内容并入名称后清空型号
        conn.execute(
            """UPDATE components SET
               name = CASE
                   WHEN model = '' THEN name
                   WHEN name = '' THEN model
                   WHEN instr(name, model) > 0 THEN name
                   ELSE name || ' ' || model
               END,
               model = ''
               WHERE model <> ''"""
        )
        create_component_indexes(conn)
        conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('version', '0')")
        conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('updated_at', ?)", (now_str(),))
        seed_options(conn)
        cleanup_tolerance_options(conn)
        apply_taxonomy_v2(conn)
        apply_taxonomy_v3(conn)


def ensure_options_schema(conn):
    """旧库 options 表补 parent 列，并允许同一小类名归属不同大类。"""
    info = {row["name"] for row in conn.execute("PRAGMA table_info(options)")}
    if "parent" in info:
        return
    conn.execute(
        """CREATE TABLE options_new (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            kind       TEXT NOT NULL,
            value      TEXT NOT NULL,
            parent     TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(kind, value, parent)
        )"""
    )
    conn.execute(
        "INSERT INTO options_new(kind, value, parent, sort_order, created_at) "
        "SELECT kind, value, '', sort_order, created_at FROM options"
    )
    conn.execute("DROP TABLE options")
    conn.execute("ALTER TABLE options_new RENAME TO options")


def seed_options(conn):
    """首次初始化时写入默认选项；之后用户删除的选项不会被重新加回。"""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'options_seeded'").fetchone():
        return
    ts = now_str()
    for kind, values in DEFAULT_OPTIONS.items():
        if kind == "subcategory":
            for parent, children in values.items():
                for index, child in enumerate(children):
                    conn.execute(
                        "INSERT OR IGNORE INTO options(kind, value, parent, sort_order, created_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (kind, child, parent, index, ts),
                    )
        else:
            for index, value in enumerate(values):
                conn.execute(
                    "INSERT OR IGNORE INTO options(kind, value, parent, sort_order, created_at) "
                    "VALUES (?, ?, '', ?, ?)",
                    (kind, value, index, ts),
                )
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('options_seeded', '1')")


def normalize_tolerance(value, allowed=None):
    """把 ±5%、+-5%、+/-5% 统一为 5%，并尽量匹配已维护的精度选项。"""
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"^(?:±|\+/-|\+-|\+|-|＋|－)\s*", "", text).strip()
    text = re.sub(r"\s+", "", text)
    if allowed:
        if text in allowed:
            return text
        if text + "%" in allowed:
            return text + "%"
    return text


def cleanup_tolerance_options(conn):
    """清理选项与已有数据里的 ± 前缀，避免 5% 和 ±5% 并存。"""
    rows = conn.execute(
        "SELECT id, value FROM options WHERE kind = 'tolerance' ORDER BY id"
    ).fetchall()
    existing = {row["value"] for row in rows}
    for row in rows:
        value = row["value"]
        normalized = normalize_tolerance(value)
        if not normalized or normalized == value:
            continue
        if normalized in existing:
            conn.execute("DELETE FROM options WHERE id = ?", (row["id"],))
        else:
            conn.execute("UPDATE options SET value = ? WHERE id = ?", (normalized, row["id"]))
            existing.discard(value)
            existing.add(normalized)
    for row in conn.execute("SELECT id, tolerance FROM components WHERE tolerance <> ''"):
        normalized = normalize_tolerance(row["tolerance"])
        if normalized != row["tolerance"]:
            conn.execute(
                "UPDATE components SET tolerance = ? WHERE id = ?",
                (normalized, row["id"]),
            )


def apply_taxonomy_v2(conn):
    """一次性把封装选项替换为整理后的常用规格（类别由 v3 拆分）。"""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'taxonomy_v2'").fetchone():
        return
    conn.execute("DELETE FROM options WHERE kind = 'package'")
    ts = now_str()
    for index, value in enumerate(DEFAULT_OPTIONS["package"]):
        conn.execute(
            "INSERT OR IGNORE INTO options(kind, value, parent, sort_order, created_at) "
            "VALUES ('package', ?, '', ?, ?)",
            (value, index, ts),
        )
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('taxonomy_v2', '1')")


def apply_taxonomy_v3(conn):
    """大类/小类拆分：选项按父子维护，元件旧类别拆成大类+小类。"""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'taxonomy_v3'").fetchone():
        return
    ts = now_str()
    # 只移除能映射到父子结构的旧细分/组合大类，保留用户自定义的大类
    for row in conn.execute("SELECT value FROM options WHERE kind = 'category'").fetchall():
        value = row["value"]
        major, sub = split_category(value)
        if value != major or sub:
            conn.execute(
                "DELETE FROM options WHERE kind = 'category' AND value = ? AND parent = ''",
                (value,),
            )
    conn.execute("DELETE FROM options WHERE kind = 'subcategory'")
    for index, (major, children) in enumerate(CATEGORY_TREE.items()):
        conn.execute(
            "INSERT OR IGNORE INTO options(kind, value, parent, sort_order, created_at) "
            "VALUES ('category', ?, '', ?, ?)",
            (major, index, ts),
        )
        for child_index, child in enumerate(children):
            conn.execute(
                "INSERT OR IGNORE INTO options(kind, value, parent, sort_order, created_at) "
                "VALUES ('subcategory', ?, ?, ?, ?)",
                (child, major, child_index, ts),
            )
    for row in conn.execute("SELECT id, category, subcategory FROM components").fetchall():
        major, sub = split_category(row["category"])
        if not sub:
            sub = str(row["subcategory"] or "").strip()
        if major != row["category"] or sub != row["subcategory"]:
            conn.execute(
                "UPDATE components SET category = ?, subcategory = ? WHERE id = ?",
                (major, sub, row["id"]),
            )
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('taxonomy_v3', '1')")


def list_options(conn):
    result = {kind: [] for kind in OPTION_KINDS}
    result["subcategory"] = {}
    for row in conn.execute(
        "SELECT kind, value, parent FROM options ORDER BY kind, parent, sort_order, id"
    ):
        kind = row["kind"]
        if kind == "subcategory":
            result["subcategory"].setdefault(row["parent"], []).append(row["value"])
        elif kind in result:
            result[kind].append(row["value"])
    return result


def add_option(conn, kind, value, parent=""):
    kind = str(kind or "").strip()
    value = str(value or "").strip()
    parent = str(parent or "").strip()
    if kind not in OPTION_KINDS:
        raise ValueError("无效的选项类型")
    if not value:
        raise ValueError("选项内容不能为空")
    if len(value) > 64:
        raise ValueError("选项内容不能超过 64 个字符")
    if kind == "subcategory":
        if not parent:
            raise ValueError("小类必须指定所属大类")
        exists = conn.execute(
            "SELECT 1 FROM options WHERE kind = 'category' AND value = ?", (parent,)
        ).fetchone()
        if not exists:
            raise ValueError("所属大类不存在: %s" % parent)
    else:
        parent = ""
    order = conn.execute(
        "SELECT COALESCE(MAX(sort_order), 0) FROM options WHERE kind = ? AND parent = ?",
        (kind, parent),
    ).fetchone()[0]
    conn.execute(
        "INSERT OR IGNORE INTO options(kind, value, parent, sort_order, created_at) VALUES (?, ?, ?, ?, ?)",
        (kind, value, parent, order + 1, now_str()),
    )
    return value


def delete_option(conn, kind, value, parent=""):
    kind = str(kind or "").strip()
    value = str(value or "").strip()
    parent = str(parent or "").strip()
    if kind not in OPTION_KINDS:
        raise ValueError("无效的选项类型")
    conn.execute(
        "DELETE FROM options WHERE kind = ? AND value = ? AND parent = ?",
        (kind, value, parent if kind == "subcategory" else ""),
    )
    if kind == "category":
        conn.execute("DELETE FROM options WHERE kind = 'subcategory' AND parent = ?", (value,))


def options_prompt_text(conn):
    """把维护的选项列表拼进 AI 提示词，便于模型优先选用。"""
    options = list_options(conn)
    lines = []
    for kind in ("category", "package", "unit", "tolerance", "ratings"):
        values = options.get(kind) or []
        if values:
            lines.append("- %s: %s" % (OPTION_LABELS[kind], "、".join(values)))
    sub_map = options.get("subcategory") or {}
    sub_parts = []
    for parent, children in sub_map.items():
        if children:
            sub_parts.append("%s：%s" % (parent, "/".join(children)))
    if sub_parts:
        lines.append("- 小类（按大类）: " + "；".join(sub_parts))
    if not lines:
        return ""
    return (
        "可选值维护列表（请优先从中选择；确实不在列表中的按实际填写，并保持用词一致）:\n"
        + "\n".join(lines)
    )


IMAGE_NAME_PATTERN = re.compile(r"^[0-9a-f]{32}\.(?:jpg|jpeg|png|webp)$")


def save_image_data_url(data_url):
    """保存拍照录入的原图，返回随机文件名。"""
    match = re.fullmatch(r"data:image/(jpeg|jpg|png|webp);base64,(.+)", data_url, re.S)
    if not match:
        raise ValueError("图片格式不支持，仅支持 JPG/PNG/WEBP")
    mime = match.group(1)
    ext = "jpg" if mime in ("jpeg", "jpg") else mime
    try:
        raw = base64.b64decode(match.group(2), validate=True)
    except Exception:  # noqa: BLE001
        raise ValueError("图片数据无效")
    if not raw:
        raise ValueError("图片数据为空")
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("原图不能超过 8MB")
    valid = (
        (ext == "jpg" and raw.startswith(b"\xff\xd8\xff"))
        or (ext == "png" and raw.startswith(b"\x89PNG\r\n\x1a\n"))
        or (ext == "webp" and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
    )
    if not valid:
        raise ValueError("图片内容与格式不符")
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex + "." + ext
    (IMAGE_DIR / name).write_bytes(raw)
    return name


def remove_image_file(name):
    if not name:
        return
    try:
        (IMAGE_DIR / name).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:  # noqa: BLE001
        sys.stderr.write("[WARN] 删除原图失败 %s: %r\n" % (name, exc))


JOB_QUEUE = queue.Queue()
JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_WORKER_STARTED = False


def start_job_worker():
    global JOB_WORKER_STARTED
    if JOB_WORKER_STARTED:
        return
    JOB_WORKER_STARTED = True
    threading.Thread(target=_job_worker, name="ai-job-worker", daemon=True).start()


def _prune_jobs_locked():
    if len(JOBS) < 100:
        return
    for job_id in list(JOBS):
        if JOBS[job_id]["status"] in ("done", "error"):
            del JOBS[job_id]
            if len(JOBS) < 80:
                break


def create_ai_job(image_data_url, hint=""):
    if not ai_enabled():
        raise RuntimeError("not_configured")
    image_name = save_image_data_url(image_data_url)
    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        _prune_jobs_locked()
        JOBS[job_id] = {
            "id": job_id,
            "status": "queued",
            "created": 0,
            "errors": [],
            "submitted_at": now_str(),
            "finished_at": "",
            "image_name": image_name,
            "image_data": image_data_url,
            "hint": hint,
        }
    JOB_QUEUE.put(job_id)
    return job_id


def public_job(job):
    return {
        "id": job["id"],
        "status": job["status"],
        "created": job["created"],
        "errors": job["errors"],
        "submitted_at": job["submitted_at"],
        "finished_at": job["finished_at"],
    }


def _job_worker():
    while True:
        job_id = JOB_QUEUE.get()
        try:
            _run_ai_job(job_id)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[AI] 后台任务 %s 异常: %r\n" % (job_id, exc))
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                if job:
                    job.update({
                        "status": "error",
                        "errors": job["errors"] + [str(exc)],
                        "finished_at": now_str(),
                        "image_data": "",
                        "image_name": "",
                    })
        finally:
            JOB_QUEUE.task_done()


def _run_ai_job(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job["status"] = "running"
        image_name = job.get("image_name", "")
        image_data = job.get("image_data", "")
        hint = job.get("hint", "")
        job["image_data"] = ""
        job["hint"] = ""

    created = 0
    errors = []
    committed = False
    try:
        items = ai_recognize(preprocess_images(image_data), hint)
        if not items:
            errors.append("未识别到元件")
        else:
            with db() as conn:
                allowed_tolerance = list_options(conn).get("tolerance", [])
                for raw in items:
                    try:
                        item = clean_payload(raw)
                    except ValueError as exc:
                        errors.append(str(exc))
                        continue
                    if allowed_tolerance:
                        item["tolerance"] = normalize_tolerance(item["tolerance"], allowed_tolerance)
                    if item["part_no"] and conn.execute(
                        "SELECT 1 FROM components WHERE part_no = ?", (item["part_no"],)
                    ).fetchone():
                        errors.append("料号已存在: %s" % item["part_no"])
                        continue
                    insert_component(conn, item, bump=False, image=image_name, reviewed=0)
                    created += 1
                if created:
                    bump_version(conn)
            committed = True
            if created:
                notify_version_change()
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc) or "识别失败")
    finally:
        if not created or not committed:
            created = 0
            remove_image_file(image_name)
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job:
                job.update({
                    "status": "done" if created else ("error" if errors else "done"),
                    "created": created,
                    "errors": errors[:20],
                    "finished_at": now_str(),
                    "image_name": "",
                })


def get_meta(conn):
    meta = {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}
    try:
        version = int(meta.get("version", "0"))
    except ValueError:
        version = 0
    return {"version": version, "updated_at": meta.get("updated_at", "")}


def bump_version(conn):
    """数据版本号 +1，任何写操作后调用，小电脑据此判断是否需要重新拉取 CSV。"""
    conn.execute("UPDATE meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key = 'version'")
    conn.execute("UPDATE meta SET value = ? WHERE key = 'updated_at'", (now_str(),))


def notify_version_change():
    """在写事务提交后调用，唤醒长轮询中的客户端。"""
    with VERSION_COND:
        VERSION_COND.notify_all()


def clean_payload(data):
    item = {}
    for field in COMPONENT_FIELDS:
        if field == "status":
            continue
        raw = data.get(field, "")
        if field == "quantity":
            raw_text = "" if raw is None else str(raw).strip()
            if raw_text == "":
                item[field] = None
            else:
                try:
                    value = int(float(raw_text.replace(",", "")))
                except (TypeError, ValueError):
                    raise ValueError("库存必须是整数")
                if value < 0:
                    raise ValueError("库存不能为负数")
                item[field] = value
        else:
            value = str(raw if raw is not None else "").strip()
            if len(value) > 500:
                value = value[:500]
            item[field] = value

    raw_status = str(data.get("status") or "registered").strip()
    status = STATUS_INPUTS.get(raw_status.lower()) or STATUS_INPUTS.get(raw_status)
    if not status:
        raise ValueError("状态只能是 待入库 或 已入库")

    item["tolerance"] = normalize_tolerance(item["tolerance"])
    major, sub = split_category(item["category"])
    if item["subcategory"]:
        alias_major, alias_sub = split_category(item["subcategory"])
        sub = alias_sub or item["subcategory"]
        if not major:
            major = alias_major
    if sub == major:
        sub = ""
    item["category"], item["subcategory"] = major, sub
    item["jlc_part_no"] = re.sub(r"\s+", "", item["jlc_part_no"]).upper()
    if item["jlc_part_no"] and not re.fullmatch(r"C\d{4,}", item["jlc_part_no"]):
        raise ValueError("嘉立创编号格式应为 C + 数字，如 C88224")

    # 名称和型号合并为一个展示名称，型号不再单独保存
    if item["model"]:
        if not item["name"]:
            item["name"] = item["model"]
        elif item["model"] not in item["name"]:
            item["name"] = item["name"] + " " + item["model"]
        item["model"] = ""

    if not item["name"]:
        raise ValueError("名称不能为空")
    if len(item["part_no"]) > 64:
        raise ValueError("料号长度不能超过 64 个字符")
    if len(item["name"]) > 128:
        raise ValueError("名称长度不能超过 128 个字符")
    if status == "registered":
        # 存放位置跟着入库状态走：仅登记时不分配位置
        item["location"] = ""
    elif not item["location"]:
        raise ValueError("已入库元件必须填写存放位置")
    item["status"] = status
    return item


def normalize_ids(payload):
    raw = payload.get("ids")
    if not isinstance(raw, list) or not raw:
        raise ValueError("ids 不能为空")
    ids = []
    for value in raw:
        try:
            item_id = int(value)
        except (TypeError, ValueError):
            continue
        if item_id > 0 and item_id not in ids:
            ids.append(item_id)
    if not ids:
        raise ValueError("ids 格式错误")
    if len(ids) > 200:
        raise ValueError("一次最多操作 200 条")
    return ids


def find_merge_candidate(conn, item, exclude_id=0):
    if item.get("part_no"):
        row = conn.execute(
            "SELECT id FROM components WHERE part_no = ? AND id <> ? LIMIT 1",
            (item["part_no"], exclude_id),
        ).fetchone()
        if row:
            return row["id"]
    if not item.get("name") or not item.get("package"):
        return 0
    row = conn.execute(
        """SELECT id FROM components
           WHERE name = ? AND package = ? AND value = ? AND unit = ? AND tolerance = ?
             AND id <> ? ORDER BY id LIMIT 1""",
        (
            item["name"], item["package"], item.get("value", ""),
            item.get("unit", ""), item.get("tolerance", ""), exclude_id,
        ),
    ).fetchone()
    return row["id"] if row else 0


def attach_merge_targets(conn, rows):
    target_ids = {int(row.get("merge_target_id") or 0) for row in rows}
    target_ids.discard(0)
    targets = {}
    if target_ids:
        placeholders = ",".join("?" * len(target_ids))
        for target in conn.execute(
            """SELECT id, part_no, name, package, value, unit, tolerance, quantity
               FROM components WHERE id IN (%s)""" % placeholders,
            tuple(target_ids),
        ):
            targets[target["id"]] = dict(target)
    for row in rows:
        row["merge_partner"] = None
    for row in rows:
        target = targets.get(int(row.get("merge_target_id") or 0))
        row["merge_target"] = target
        if not target:
            row["merge_target_id"] = 0
    # 让被指向的另一条也带上重复标记，列表里两条都能看到
    index = {int(row["id"]): row for row in rows}
    for row in rows:
        target = row.get("merge_target")
        if not target:
            continue
        target_row = index.get(int(target["id"]))
        if target_row is None or target_row.get("merge_target") or target_row.get("merge_partner"):
            continue
        target_row["merge_partner"] = {
            "id": row["id"],
            "name": row.get("name", ""),
            "package": row.get("package", ""),
            "value": row.get("value", ""),
            "unit": row.get("unit", ""),
            "tolerance": row.get("tolerance", ""),
            "quantity": row.get("quantity"),
        }


def duplicate_group_ids(conn, item_id):
    """返回与指定记录直接 / 间接疑似重复的一组 id。"""
    ids = set()
    queue = [int(item_id)]
    while queue and len(ids) < 500:
        current = queue.pop()
        if current in ids:
            continue
        row = conn.execute(
            "SELECT id, merge_target_id FROM components WHERE id = ?", (current,)
        ).fetchone()
        if not row:
            continue
        ids.add(current)
        target = int(row["merge_target_id"] or 0)
        if target:
            queue.append(target)
        for child in conn.execute(
            "SELECT id FROM components WHERE merge_target_id = ?", (current,)
        ):
            queue.append(int(child["id"]))
    return sorted(ids)


def insert_component(conn, item, bump=True, image="", reviewed=1, merge_target_id=None):
    ts = now_str()
    if merge_target_id is None:
        merge_target_id = find_merge_candidate(conn, item)
    cur = conn.execute(
        """INSERT INTO components
           (part_no, name, brand, source, model, category, subcategory, package, parameters, value, unit, tolerance, ratings,
            jlc_part_no, quantity, location, status, note, image, reviewed, merge_target_id, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            item["part_no"], item["name"], item["brand"], item["source"], item["model"],
            item["category"], item["subcategory"], item["package"],
            item["parameters"], item["value"], item["unit"], item["tolerance"], item["ratings"],
            item["jlc_part_no"], item["quantity"], item["location"], item["status"], item["note"],
            image, reviewed, merge_target_id, ts, ts,
        ),
    )
    if bump:
        bump_version(conn)
    return cur.lastrowid


def update_component(conn, item_id, item):
    existing = conn.execute(
        "SELECT merge_target_id, name, package, value, unit, tolerance FROM components WHERE id = ?",
        (item_id,),
    ).fetchone()
    # 已手动忽略过重复、且关键字段没变时，不重新打重复标记
    unchanged = (
        existing is not None
        and not int(existing["merge_target_id"] or 0)
        and all(
            (existing[key] or "") == (item[key] or "")
            for key in ("name", "package", "value", "unit", "tolerance")
        )
    )
    merge_target_id = 0 if unchanged else find_merge_candidate(conn, item, exclude_id=item_id)
    conn.execute(
        """UPDATE components SET
           part_no = ?, name = ?, brand = ?, source = ?, model = ?, category = ?, subcategory = ?, package = ?,
           parameters = ?, value = ?, unit = ?, tolerance = ?, ratings = ?, jlc_part_no = ?,
           quantity = ?, location = ?, status = ?, note = ?, merge_target_id = ?, updated_at = ?
           WHERE id = ?""",
        (
            item["part_no"], item["name"], item["brand"], item["source"], item["model"],
            item["category"], item["subcategory"], item["package"],
            item["parameters"], item["value"], item["unit"], item["tolerance"], item["ratings"], item["jlc_part_no"],
            item["quantity"], item["location"], item["status"], item["note"],
            merge_target_id, now_str(), item_id,
        ),
    )
    bump_version(conn)


MERGE_TEXT_FIELDS = (
    "part_no", "name", "brand", "source", "category", "subcategory", "package", "value",
    "unit", "tolerance", "ratings", "parameters", "jlc_part_no", "note",
)


def apply_merge_overrides(conn, target_id, fields):
    """合并后按人工选择覆盖目标字段：可选目标值、来源值或自定义值。"""
    if not isinstance(fields, dict) or not fields:
        return
    updates = {}
    for field in MERGE_TEXT_FIELDS:
        if field in fields:
            value = str(fields[field] if fields[field] is not None else "").strip()
            updates[field] = value[:500]
    if "name" in updates and not updates["name"]:
        raise ValueError("名称不能为空")
    if updates.get("part_no"):
        clash = conn.execute(
            "SELECT 1 FROM components WHERE part_no = ? AND id <> ?",
            (updates["part_no"], target_id),
        ).fetchone()
        if clash:
            raise ValueError("料号已存在: %s" % updates["part_no"])
    if "quantity" in fields:
        raw = fields["quantity"]
        text_value = "" if raw is None else str(raw).strip()
        if text_value == "":
            updates["quantity"] = None
        else:
            try:
                qty = int(float(text_value.replace(",", "")))
            except (TypeError, ValueError):
                raise ValueError("库存必须是整数")
            if qty < 0:
                raise ValueError("库存不能为负数")
            updates["quantity"] = qty
    if not updates:
        return
    updates["updated_at"] = now_str()
    sets = ", ".join("%s = ?" % key for key in updates)
    conn.execute(
        "UPDATE components SET %s WHERE id = ?" % sets,
        list(updates.values()) + [target_id],
    )


def get_component(conn, item_id):
    row = conn.execute("SELECT * FROM components WHERE id = ?", (item_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    attach_merge_targets(conn, [data])
    return data


VALUE_PREFIX = {
    "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3,
    "k": 1e3, "g": 1e9, "r": 1.0,
}
# 注意：M 与 m 区分大小写，单独处理
VALUE_PREFIX_UPPER = {"M": 1e6, "G": 1e9, "K": 1e3, "R": 1.0}


def value_sort_key(row):
    value = (row.get("value") or "").strip().replace("µ", "u").replace("μ", "u")
    unit = (row.get("unit") or "").strip()
    if unit and value.lower().endswith(unit.lower()):
        value = value[: -len(unit)].strip()
    group = {"Ω": 1, "F": 2, "H": 3, "V": 4, "A": 5, "W": 6}.get(unit, 9)
    text = (value + unit).lower()
    if not value:
        return (group, 2, 0.0, text)
    match = re.fullmatch(r"(\d+)([pnuµmkKMGR])(\d+)", value)
    if match:
        prefix = match.group(2)
        number = float(match.group(1) + "." + match.group(3))
        multiplier = VALUE_PREFIX_UPPER.get(prefix, VALUE_PREFIX.get(prefix.lower(), 1.0))
        return (group, 0, number * multiplier, text)
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([pnuµmkKMGR]?)", value)
    if match:
        prefix = match.group(2)
        multiplier = VALUE_PREFIX_UPPER.get(prefix, VALUE_PREFIX.get(prefix.lower(), 1.0))
        return (group, 0, float(match.group(1)) * multiplier, text)
    return (group, 1, 0.0, text)


SORTABLE_FIELDS = (
    "part_no", "name", "brand", "category", "subcategory", "package", "value", "unit",
    "tolerance", "ratings", "quantity", "status", "location", "updated_at",
)


FILTERABLE_FIELDS = (
    "category", "subcategory", "package", "unit",
    "tolerance", "ratings", "status", "quantity",
)


def query_components(
    conn, q, category, status, page, page_size, sort="", order="desc",
    subcategory="", field="", value="",
):
    where, params = [], []
    if category and "|" in category:
        category, subcategory = [part.strip() for part in category.split("|", 1)]
    if q:
        like = "%" + q + "%"
        where.append(
            "(part_no LIKE ? OR name LIKE ? OR brand LIKE ? OR source LIKE ? OR model LIKE ? OR parameters LIKE ? "
            "OR category LIKE ? OR subcategory LIKE ? "
            "OR value LIKE ? OR tolerance LIKE ? OR ratings LIKE ? OR jlc_part_no LIKE ? OR location LIKE ? OR note LIKE ?)"
        )
        params.extend([like] * 14)
    if category:
        where.append("category = ?")
        params.append(category)
    if subcategory:
        where.append("subcategory = ?")
        params.append(subcategory)
    if field == "duplicate":
        if value != "":
            try:
                duplicate_id = int(value)
            except (TypeError, ValueError):
                raise ValueError("重复筛选参数需要记录 id")
            group = duplicate_group_ids(conn, duplicate_id)
            if group:
                where.append("id IN (%s)" % ",".join("?" * len(group)))
                params.extend(group)
            else:
                where.append("1 = 0")
    elif field:
        if field not in FILTERABLE_FIELDS:
            raise ValueError("不支持的筛选栏目: %s" % field)
        if value != "":
            if field == "quantity":
                try:
                    quantity_value = int(value)
                except (TypeError, ValueError):
                    raise ValueError("库存筛选需要填写整数")
                where.append("quantity = ?")
                params.append(quantity_value)
            else:
                where.append(field + " = ?")
                params.append(value)
    if status in ("registered", "stored"):
        where.append("status = ?")
        params.append(status)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    total = conn.execute("SELECT COUNT(*) FROM components" + where_sql, params).fetchone()[0]
    if sort == "value":
        rows = conn.execute("SELECT * FROM components" + where_sql, params).fetchall()
        items = [dict(row) for row in rows]
        items.sort(key=value_sort_key, reverse=(order == "desc"))
        start = (page - 1) * page_size
        items = items[start:start + page_size]
    elif sort in SORTABLE_FIELDS:
        direction = "DESC" if order == "desc" else "ASC"
        if sort == "quantity":
            order_sql = "quantity IS NULL, quantity %s, id %s" % (direction, direction)
        else:
            order_sql = "%s COLLATE NOCASE %s, id %s" % (sort, direction, direction)
        rows = conn.execute(
            "SELECT * FROM components" + where_sql + " ORDER BY " + order_sql + " LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
        items = [dict(row) for row in rows]
    else:
        rows = conn.execute(
            "SELECT * FROM components" + where_sql + " ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
        items = [dict(row) for row in rows]
    attach_merge_targets(conn, items)
    return items, total


def build_csv(conn):
    rows = conn.execute("SELECT * FROM components ORDER BY part_no COLLATE NOCASE, id").fetchall()
    buf = io.StringIO()
    buf.write("\ufeff")  # BOM，便于 Excel 直接打开中文
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(CSV_HEADERS)
    for row in rows:
        writer.writerow([
            row["part_no"], row["name"], row["model"], row["category"], row["subcategory"], row["package"],
            row["parameters"], "" if row["quantity"] is None else row["quantity"], row["location"],
            STATUS_LABELS.get(row["status"], row["status"]), row["note"], row["updated_at"],
            row["jlc_part_no"], row["value"], row["unit"], row["tolerance"], row["brand"],
            row["ratings"], row["source"],
        ])
    return buf.getvalue(), len(rows)


def import_csv(conn, text):
    """按料号新增或更新。表头支持中英文别名；无状态列时按位置推断。"""
    text = text.lstrip("\ufeff")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ValueError("CSV 内容为空")
    header = [ALIAS_LOOKUP.get((h or "").strip().lower()) for h in rows[0]]
    if "part_no" not in header or "name" not in header:
        raise ValueError("CSV 表头缺少「料号」或「名称」列")
    has_status = "status" in header

    created = updated = skipped = 0
    errors = []
    ts = now_str()
    for line_no, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue
        data = {}
        for idx, field in enumerate(header):
            if field and idx < len(row):
                data[field] = row[idx]
        if not has_status:
            data["status"] = "stored" if str(data.get("location", "")).strip() else "registered"
        try:
            item = clean_payload(data)
        except ValueError as exc:
            skipped += 1
            if len(errors) < 20:
                errors.append("第 %d 行: %s" % (line_no, exc))
            continue

        existing = None
        if item["part_no"]:
            existing = conn.execute(
                "SELECT id FROM components WHERE part_no = ?", (item["part_no"],)
            ).fetchone()
        if existing:
            conn.execute(
                """UPDATE components SET
                   name = ?, brand = ?, source = ?, model = ?, category = ?, subcategory = ?, package = ?, parameters = ?,
                   value = ?, unit = ?, tolerance = ?, ratings = ?, jlc_part_no = ?,
                   quantity = ?, location = ?, status = ?, note = ?, merge_target_id = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    item["name"], item["brand"], item["source"], item["model"], item["category"],
                    item["subcategory"], item["package"], item["parameters"],
                    item["value"], item["unit"], item["tolerance"], item["ratings"], item["jlc_part_no"],
                    item["quantity"], item["location"], item["status"], item["note"],
                    find_merge_candidate(conn, item, exclude_id=existing["id"]), ts, existing["id"],
                ),
            )
            updated += 1
        else:
            conn.execute(
                """INSERT INTO components
                   (part_no, name, brand, source, model, category, subcategory, package, parameters, value, unit, tolerance, ratings, jlc_part_no,
                    quantity, location, status, note, merge_target_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item["part_no"], item["name"], item["brand"], item["source"], item["model"],
                    item["category"], item["subcategory"], item["package"],
                    item["parameters"], item["value"], item["unit"], item["tolerance"], item["ratings"], item["jlc_part_no"],
                    item["quantity"], item["location"], item["status"], item["note"],
                    find_merge_candidate(conn, item), ts, ts,
                ),
            )
            created += 1
    if created or updated:
        bump_version(conn)
    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "error_count": skipped,
    }


# ---------- 视觉识别 ----------

def ai_enabled():
    return bool(AI_BASE_URL and AI_MODEL)


def ai_recognize(image_data_urls, hint=""):
    """调用 OpenAI 兼容的视觉模型，返回规范化后的元件列表。"""
    if not ai_enabled():
        raise RuntimeError("not_configured")
    if isinstance(image_data_urls, str):
        image_data_urls = [image_data_urls]

    user_text = "请识别照片中的电子元件。"
    if hint.strip():
        user_text += "\n补充说明：" + hint.strip()
    user_content = [{"type": "text", "text": user_text}]
    user_content.extend(
        {"type": "image_url", "image_url": {"url": url}} for url in image_data_urls
    )

    system_prompt = AI_SYSTEM_PROMPT
    try:
        with db() as conn:
            extra = options_prompt_text(conn)
        if extra:
            system_prompt = system_prompt + "\n\n" + extra
    except Exception:  # noqa: BLE001
        pass

    payload = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.1,
        "max_tokens": 4000,
        "stream": False,
    }
    headers = {"Content-Type": "application/json"}
    if AI_API_KEY:
        headers["Authorization"] = "Bearer " + AI_API_KEY

    # 模型偶发返回空内容或截断，重试一次
    last_error = None
    for _ in range(2):
        try:
            return parse_ai_items(request_ai_content(payload, headers))
        except ValueError as exc:
            last_error = exc
            message = str(exc)
            if "为空" in message or "JSON" in message:
                continue
            raise
    raise last_error


def request_ai_content(payload, headers):
    request = urllib.request.Request(
        AI_BASE_URL + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=AI_TIMEOUT) as response:
            body = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise ValueError("视觉模型调用失败（HTTP %d）：%s" % (exc.code, detail))
    except urllib.error.URLError as exc:
        raise ValueError("无法连接视觉模型服务：%s" % exc.reason)
    except (TimeoutError, socket.timeout):
        raise ValueError("视觉模型调用超时")

    try:
        content = body["choices"][0]["message"].get("content", "")
    except (KeyError, IndexError, TypeError):
        raise ValueError("视觉模型返回格式异常")
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    content = (content or "").strip()
    if not content:
        raise ValueError("视觉模型返回内容为空")
    return content


def parse_ai_items(content):
    content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
    content = re.sub(r"\s*```$", "", content)
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("视觉模型没有返回可解析的 JSON")
        data = json.loads(content[start:end + 1])

    raw_items = data.get("items", []) if isinstance(data, dict) else []
    if not isinstance(raw_items, list):
        raise ValueError("视觉模型返回的 items 不是数组")

    items = []
    for raw in raw_items[:30]:
        if not isinstance(raw, dict):
            continue
        item = normalize_ai_item(raw)
        if item:
            items.append(item)
    return items


JLC_PART_RE = re.compile(r"(?<![A-Z0-9-])C\d{4,}(?![0-9])")
INTERNAL_PART_RE = re.compile(r"\b\d{3,4}-[A-Z]{1,3}-[A-Z]?\d{1,3}-\d{2,4}\b")
CHIP_PACKAGE_RE = re.compile(r"\b(0201|0402|0603|0805|1206|1210|1812|2010|2512)\b")


def normalize_ai_item(raw):
    def text(field, limit):
        return str(raw.get(field, "") or "").strip()[:limit]

    model = text("model", 128)
    brand = text("brand", 128)
    note = text("note", 500)
    name = text("name", 128)
    if not name:
        if not model:
            return None
        name = model
        note = (note + "；" if note else "") + "标签未印名称，暂用型号，请人工确认"

    quantity = None
    raw_quantity = raw.get("quantity")
    if raw_quantity not in (None, ""):
        quantity_text = str(raw_quantity).replace(",", "").strip()
        try:
            quantity = int(float(quantity_text))
        except (TypeError, ValueError):
            match = re.search(r"\d+", quantity_text)
            quantity = int(match.group(0)) if match else None
        if quantity is not None and quantity < 0:
            quantity = None

    part_no = text("part_no", 64)
    parameters = text("parameters", 500)
    package = text("package", 64)
    value = text("value", 64)
    unit = text("unit", 16).strip()
    tolerance = text("tolerance", 32)
    ratings = text("ratings", 128)
    jlc = re.sub(r"\s+", "", text("jlc_part_no", 32)).upper()

    search_text = " ".join([part_no, model, note, parameters, package])
    if not JLC_PART_RE.fullmatch(jlc):
        match = JLC_PART_RE.search(search_text)
        jlc = match.group(0) if match else ""

    if not part_no or part_no.upper().startswith("AUTO-"):
        part_no = ""
        match = INTERNAL_PART_RE.search(search_text)
        if match:
            part_no = match.group(0)
    if JLC_PART_RE.fullmatch(part_no):
        # 嘉立创编号不是料号，单独存放
        if not jlc:
            jlc = part_no
        part_no = ""
    if part_no:
        # 料号已经单独保存，不再在备注里重复写成库位
        note = re.sub(
            r"(?:柜号\s*[/／]\s*)?(?:库位|柜号|存放位置|位置)[：:]\s*"
            + re.escape(part_no)
            + r"\s*[；;，,]?",
            "",
            note,
        ).strip("；;，, ")

    if not package:
        match = CHIP_PACKAGE_RE.search(" ".join([model, note, parameters]))
        if match:
            package = match.group(1)

    unit_map = {"ohm": "Ω", "ohms": "Ω", "欧姆": "Ω", "欧": "Ω", "ω": "Ω"}
    unit = unit_map.get(unit.lower(), unit)

    # 名称标准化：阻容感用通用名；其余元件用型号作为名称，大类/小类分别保存
    category, subcategory = split_category(text("category", 64))
    raw_sub = text("subcategory", 64)
    if raw_sub:
        sub_major, sub_alias = split_category(raw_sub)
        subcategory = sub_alias or raw_sub
        if not category:
            category = sub_major
    name_category = name + " " + category
    is_passive = False
    for keyword in ("电阻", "电容", "电感"):
        if keyword in name_category:
            name = keyword
            if not category:
                category = keyword
            is_passive = True
            break
    if not is_passive:
        # 只有电阻/电容/电感有值和公差，其它元件这几项留空
        value = ""
        unit = ""
        tolerance = ""
        if model:
            # 如 肖特基二极管 + SS54 → 名称 SS54，大类 二极管，小类 肖特基
            name = model
            note = note.replace("标签未印名称，暂用型号，请人工确认", "").strip("；;，, ")
        model = ""
    else:
        model = ""

    return {
        "part_no": part_no,
        "name": name,
        "brand": brand,
        "model": model,
        "category": category,
        "subcategory": subcategory,
        "package": package,
        "parameters": parameters,
        "value": value,
        "unit": unit,
        "tolerance": tolerance,
        "ratings": ratings,
        "jlc_part_no": jlc,
        "quantity": quantity,
        "location": "",
        "status": "registered",
        "note": note,
    }


def _decode_image(data_url):
    match = re.fullmatch(r"data:image/[a-zA-Z0-9.+-]+;base64,(.+)", data_url, re.S)
    if not match:
        return None
    try:
        raw = base64.b64decode(match.group(1), validate=False)
        return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        return None


def _order_quad(points):
    points = np.array(points, dtype="float32")
    sums = points.sum(axis=1)
    diffs = np.diff(points, axis=1).ravel()
    return np.array([
        points[np.argmin(sums)],
        points[np.argmin(diffs)],
        points[np.argmax(sums)],
        points[np.argmax(diffs)],
    ], dtype="float32")


def _find_label_quad(image):
    """在照片中找最可能为标签/纸片的亮色矩形区域，返回四个角点。"""
    height, width = image.shape[:2]
    scale = min(1.0, 1400.0 / float(max(height, width)))
    small = cv2.resize(image, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA)

    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 2] > 165) & (hsv[:, :, 1] < 75)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    image_area = float(small.shape[0] * small.shape[1])
    best_box, best_score = None, 0.0
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
        area = cv2.contourArea(contour)
        if area < image_area * 0.04:
            continue
        (_, _), (rect_w, rect_h), _ = cv2.minAreaRect(contour)
        if rect_w < 60 or rect_h < 60:
            continue
        aspect = max(rect_w, rect_h) / max(1.0, min(rect_w, rect_h))
        if aspect > 5.0:
            continue
        rectangularity = area / max(1.0, rect_w * rect_h)
        if rectangularity < 0.5:
            continue
        score = area * rectangularity
        if score > best_score:
            best_score = score
            best_box = cv2.boxPoints(cv2.minAreaRect(contour)) / scale
    return best_box


def _warp_label(image, quad, max_side=2200):
    quad = _order_quad(quad)
    center = quad.mean(axis=0)
    quad = (quad - center) * 1.05 + center
    width = int(round(max(np.linalg.norm(quad[0] - quad[1]), np.linalg.norm(quad[2] - quad[3]))))
    height = int(round(max(np.linalg.norm(quad[0] - quad[3]), np.linalg.norm(quad[1] - quad[2]))))
    if width < 80 or height < 80:
        return None
    aspect = width / float(height)
    if aspect < 0.2 or aspect > 5.0:
        return None
    target = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    matrix = cv2.getPerspectiveTransform(quad, target)
    warped = cv2.warpPerspective(
        image, matrix, (width, height), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255)
    )
    return _resize_max(warped, max_side)


def _resize_max(image, max_side):
    height, width = image.shape[:2]
    scale = min(1.0, max_side / float(max(height, width)))
    if scale >= 1.0:
        return image
    return cv2.resize(image, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA)


def _deskew(image):
    """用水平投影方差估计小角度倾斜并校正。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape
    scale = min(1.0, 1200.0 / float(max(height, width)))
    small = cv2.resize(gray, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA)
    binary = cv2.adaptiveThreshold(
        small, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 12
    )
    best_angle, best_score = 0.0, -1.0
    for angle in np.arange(-6.0, 6.01, 0.5):
        matrix = cv2.getRotationMatrix2D((small.shape[1] / 2.0, small.shape[0] / 2.0), angle, 1.0)
        rotated = cv2.warpAffine(
            binary, matrix, (small.shape[1], small.shape[0]), flags=cv2.INTER_NEAREST, borderValue=0
        )
        score = float(rotated.sum(axis=1).astype(np.float64).var())
        if score > best_score:
            best_score, best_angle = score, float(angle)
    if abs(best_angle) < 0.5:
        return image
    matrix = cv2.getRotationMatrix2D((width / 2.0, height / 2.0), best_angle, 1.0)
    return cv2.warpAffine(image, matrix, (width, height), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))


def _scan_binarize(image):
    """模拟扫描件：去阴影和褶皱、增强对比，用滞后阈值只保留有深色笔迹的区域。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.fastNlMeansDenoising(gray, None, h=12, templateWindowSize=7, searchWindowSize=21)
    gray = cv2.bilateralFilter(gray, 5, 45, 45)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31))
    background = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel)
    background = cv2.GaussianBlur(background, (0, 0), 15)
    background = np.maximum(background, 1)
    flat = cv2.divide(gray, background, scale=255)
    flat = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(flat)
    flat = cv2.medianBlur(flat, 3)

    # 滞后阈值：弱阈值连通域必须包含明显的深色像素才保留，避免把袋面纹理放大成噪点
    strong = (flat < 120).astype(np.uint8) * 255
    weak = (flat < 190).astype(np.uint8) * 255
    count, labels, stats, _ = cv2.connectedComponentsWithStats(weak, 8, cv2.CV_32S)
    keep = np.zeros(count, dtype=bool)
    keep[np.unique(labels[strong > 0])] = True
    keep &= stats[:, cv2.CC_STAT_AREA] >= 30
    keep[0] = False
    foreground = keep[labels].astype(np.uint8) * 255

    if cv2.countNonZero(foreground) < image.shape[0] * image.shape[1] * 0.0003:
        # 几乎没有深色笔迹（如浅色铅笔），退回自适应阈值
        binary = cv2.adaptiveThreshold(
            flat, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 51, 13
        )
    else:
        binary = 255 - foreground
    binary = cv2.medianBlur(binary, 3)
    return cv2.copyMakeBorder(binary, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)


def _enhance_image(image, max_side=2200):
    """找不到标签区域时的兜底增强：彩色、CLAHE、轻度锐化。"""
    image = _resize_max(image, max_side)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    l_channel = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(l_channel)
    image = cv2.cvtColor(cv2.merge([l_channel, a_channel, b_channel]), cv2.COLOR_LAB2BGR)
    blurred = cv2.GaussianBlur(image, (0, 0), 1.2)
    image = cv2.addWeighted(image, 1.6, blurred, -0.6, 0)
    ok, encoded = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    if not ok:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(encoded.tobytes()).decode("ascii")


def _encode_data_url(image, ext, params=None):
    ok, encoded = cv2.imencode(ext, image, params or [])
    if not ok:
        return None
    mime = "jpeg" if ext == ".jpg" else "png"
    return "data:image/%s;base64,%s" % (mime, base64.b64encode(encoded.tobytes()).decode("ascii"))


def preprocess_images(data_url, max_side=2200):
    """扫描式前处理：裁剪标签、透视拉正、去倾斜、去阴影、二值化。

    返回两张图：黑白扫描件 + 彩色拉正图。手写笔迹、彩色标记在二值化后可能丢失，
    两张一起交给模型可以互相校验。
    """
    if cv2 is None or not AI_PREPROCESS:
        return [data_url]
    image = _decode_image(data_url)
    if image is None:
        return [data_url]
    try:
        quad = _find_label_quad(image)
        if quad is not None:
            warped = _warp_label(image, quad, max_side)
            if warped is not None:
                rectified = _deskew(warped)
                scan_url = _encode_data_url(_scan_binarize(rectified), ".png")
                color_url = _encode_data_url(rectified, ".jpg", [int(cv2.IMWRITE_JPEG_QUALITY), 92])
                if scan_url and color_url:
                    return [scan_url, color_url]
        enhanced = _enhance_image(image, max_side)
        return [enhanced] if enhanced else [data_url]
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("[AI] 图像前处理失败，使用原图: %r\n" % exc)
        return [data_url]


class Handler(BaseHTTPRequestHandler):
    server_version = "ComponentLibrary/0.2"
    protocol_version = "HTTP/1.1"

    # ---------- 基础响应 ----------

    def json_response(self, status, payload, extra_headers=None):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def json_ok(self, data):
        self.json_response(200, {"ok": True, "data": data})

    def json_error(self, status, message):
        self.json_response(status, {"ok": False, "error": message})

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Content-Length 无效")
        if length <= 0:
            raise ValueError("请求体为空")
        if length > MAX_BODY:
            raise ValueError("请求体过大")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("请求体不是合法的 JSON")
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return payload

    def serve_static(self, rel_path):
        rel_path = rel_path.split("?")[0]
        target = (STATIC_DIR / rel_path).resolve()
        if not target.is_relative_to(STATIC_DIR) or not target.is_file():
            return self.json_error(404, "文件不存在")
        data = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def serve_image(self, name):
        if not IMAGE_NAME_PATTERN.fullmatch(name):
            return self.json_error(404, "图片不存在")
        target = (IMAGE_DIR / name).resolve()
        if not target.is_relative_to(IMAGE_DIR.resolve()) or not target.is_file():
            return self.json_error(404, "图片不存在")
        data = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (now_str(), fmt % args))

    # ---------- 路由 ----------

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                return self.serve_static("index.html")
            if path.startswith("/static/"):
                return self.serve_static(path[len("/static/"):])
            if path.startswith("/api/images/"):
                return self.serve_image(path[len("/api/images/"):])
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/api/stats":
                return self.handle_stats()
            if path == "/api/version":
                return self.handle_version()
            if path == "/api/categories":
                return self.handle_categories()
            if path == "/options":
                return self.serve_static("options.html")
            if path == "/api/options":
                with db() as conn:
                    return self.json_ok(list_options(conn))
            if path == "/api/components":
                return self.handle_list(query)
            single_match = re.fullmatch(r"/api/components/(\d+)", path)
            if single_match:
                with db() as conn:
                    row = get_component(conn, int(single_match.group(1)))
                if not row:
                    return self.json_error(404, "元件不存在")
                return self.json_ok(row)
            if path == "/api/pending":
                return self.handle_pending(query)
            if path == "/api/watch":
                return self.handle_watch(query)
            if path == "/api/export.csv":
                return self.handle_csv_export()
            if path == "/api/ai/status":
                return self.json_ok({
                    "enabled": ai_enabled(),
                    "model": AI_MODEL,
                })
            job_match = re.fullmatch(r"/api/ai/jobs/([0-9a-f]{12})", path)
            if job_match:
                with JOBS_LOCK:
                    job = JOBS.get(job_match.group(1))
                    if not job:
                        return self.json_error(404, "任务不存在")
                    data = public_job(job)
                return self.json_ok(data)
            return self.json_error(404, "接口不存在")
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[ERROR] GET %s: %r\n" % (self.path, exc))
            return self.json_error(500, "服务器内部错误: %s" % exc)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if path == "/api/components":
                payload = self.read_json()
                item = clean_payload(payload)
                with db() as conn:
                    if item["part_no"] and conn.execute(
                        "SELECT 1 FROM components WHERE part_no = ?", (item["part_no"],)
                    ).fetchone():
                        return self.json_error(409, "料号已存在: %s" % item["part_no"])
                    item_id = insert_component(conn, item)
                    row = get_component(conn, item_id)
                notify_version_change()
                return self.json_response(201, {"ok": True, "data": row})
            if path == "/api/components/batch":
                return self.handle_batch(self.read_json())
            if path == "/api/import":
                payload = self.read_json()
                text = payload.get("csv")
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("缺少 csv 内容")
                with db() as conn:
                    result = import_csv(conn, text)
                if result["created"] or result["updated"]:
                    notify_version_change()
                return self.json_ok(result)
            if path == "/api/stock-in":
                return self.handle_stock_in(self.read_json())
            if path == "/api/options":
                payload = self.read_json()
                with db() as conn:
                    add_option(conn, payload.get("kind"), payload.get("value"), payload.get("parent"))
                    data = list_options(conn)
                return self.json_ok(data)
            if path == "/api/ai/recognize":
                return self.handle_ai_recognize(self.read_json())
            if path == "/api/ai/jobs":
                if not ai_enabled():
                    return self.json_error(503, "服务端未配置视觉模型")
                payload = self.read_json()
                image = payload.get("image")
                if not isinstance(image, str) or not image.strip():
                    raise ValueError("缺少图片")
                hint = str(payload.get("hint") or "")[:200]
                job_id = create_ai_job(image, hint)
                return self.json_response(202, {"ok": True, "data": {"job_id": job_id}})
            if path == "/api/device/components":
                return self.handle_device_add(self.read_json())
            if path == "/api/components/bulk-review":
                return self.handle_bulk_review(self.read_json())
            if path == "/api/components/bulk-merge":
                return self.handle_bulk_merge(self.read_json())
            if path == "/api/components/bulk-delete":
                return self.handle_bulk_delete(self.read_json())
            if path == "/api/components/ignore-merge":
                return self.handle_ignore_merge(self.read_json())
            if path == "/api/components/merge":
                return self.handle_merge_multi(self.read_json())
            merge_match = re.fullmatch(r"/api/components/(\d+)/merge", path)
            if merge_match:
                try:
                    payload = self.read_json()
                except ValueError:
                    payload = {}
                return self.handle_merge(int(merge_match.group(1)), payload)
            review_match = re.fullmatch(r"/api/components/(\d+)/review", path)
            if review_match:
                return self.handle_review(int(review_match.group(1)))
            return self.json_error(404, "接口不存在")
        except ValueError as exc:
            return self.json_error(400, str(exc))
        except sqlite3.IntegrityError as exc:
            return self.json_error(409, "数据冲突（可能料号重复）: %s" % exc)
        except sqlite3.OperationalError as exc:
            return self.json_error(503, "数据库繁忙，请重试: %s" % exc)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[ERROR] POST %s: %r\n" % (self.path, exc))
            return self.json_error(500, "服务器内部错误: %s" % exc)

    def do_PUT(self):
        path = urlparse(self.path).path
        match = re.fullmatch(r"/api/components/(\d+)", path)
        if not match:
            return self.json_error(404, "接口不存在")
        item_id = int(match.group(1))
        try:
            item = clean_payload(self.read_json())
            with db() as conn:
                if not conn.execute("SELECT 1 FROM components WHERE id = ?", (item_id,)).fetchone():
                    return self.json_error(404, "元件不存在")
                clash = None
                if item["part_no"]:
                    clash = conn.execute(
                        "SELECT 1 FROM components WHERE part_no = ? AND id <> ?", (item["part_no"], item_id)
                    ).fetchone()
                if clash:
                    return self.json_error(409, "料号已存在: %s" % item["part_no"])
                update_component(conn, item_id, item)
                row = get_component(conn, item_id)
            notify_version_change()
            return self.json_ok(row)
        except ValueError as exc:
            return self.json_error(400, str(exc))
        except sqlite3.IntegrityError as exc:
            return self.json_error(409, "数据冲突（可能料号重复）: %s" % exc)
        except sqlite3.OperationalError as exc:
            return self.json_error(503, "数据库繁忙，请重试: %s" % exc)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[ERROR] PUT %s: %r\n" % (self.path, exc))
            return self.json_error(500, "服务器内部错误: %s" % exc)

    def do_DELETE(self):
        path = urlparse(self.path).path
        if path == "/api/options":
            try:
                payload = self.read_json()
                with db() as conn:
                    delete_option(conn, payload.get("kind"), payload.get("value"), payload.get("parent"))
                    data = list_options(conn)
                return self.json_ok(data)
            except ValueError as exc:
                return self.json_error(400, str(exc))
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[ERROR] DELETE %s: %r\n" % (self.path, exc))
                return self.json_error(500, "服务器内部错误: %s" % exc)
        match = re.fullmatch(r"/api/components/(\d+)", path)
        if not match:
            return self.json_error(404, "接口不存在")
        item_id = int(match.group(1))
        image_to_delete = ""
        try:
            with db() as conn:
                row = conn.execute("SELECT image FROM components WHERE id = ?", (item_id,)).fetchone()
                if not row:
                    return self.json_error(404, "元件不存在")
                conn.execute("DELETE FROM components WHERE id = ?", (item_id,))
                conn.execute("UPDATE components SET merge_target_id = 0 WHERE merge_target_id = ?", (item_id,))
                if row["image"]:
                    still_used = conn.execute(
                        "SELECT 1 FROM components WHERE image = ? LIMIT 1", (row["image"],)
                    ).fetchone()
                    if not still_used:
                        image_to_delete = row["image"]
                bump_version(conn)
            if image_to_delete:
                remove_image_file(image_to_delete)
            notify_version_change()
            return self.json_ok({"id": item_id})
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[ERROR] DELETE %s: %r\n" % (self.path, exc))
            return self.json_error(500, "服务器内部错误: %s" % exc)

    # ---------- 接口实现 ----------

    def handle_stats(self):
        with db() as conn:
            row = conn.execute(
                """SELECT COUNT(*) AS total,
                          COALESCE(SUM(quantity), 0) AS total_quantity,
                          COALESCE(SUM(status = 'stored'), 0) AS stored,
                          COALESCE(SUM(status = 'registered'), 0) AS registered,
                          COALESCE(SUM(quantity = 0), 0) AS zero_stock
                   FROM components"""
            ).fetchone()
            categories = conn.execute(
                "SELECT COUNT(DISTINCT category) FROM components WHERE category <> ''"
            ).fetchone()[0]
            meta = get_meta(conn)
        self.json_ok({
            "total": row["total"],
            "total_quantity": row["total_quantity"],
            "stored": row["stored"],
            "registered": row["registered"],
            "zero_stock": row["zero_stock"],
            "categories": categories,
            "version": meta["version"],
            "updated_at": meta["updated_at"],
        })

    def handle_version(self):
        with db() as conn:
            meta = get_meta(conn)
            count = conn.execute("SELECT COUNT(*) FROM components").fetchone()[0]
        self.json_ok({
            "version": meta["version"],
            "updated_at": meta["updated_at"],
            "components": count,
            "etag": '"v%d"' % meta["version"],
        })

    def handle_categories(self):
        with db() as conn:
            rows = conn.execute(
                "SELECT DISTINCT category FROM components WHERE category <> '' ORDER BY category COLLATE NOCASE"
            ).fetchall()
        self.json_ok([row["category"] for row in rows])

    def handle_list(self, query):
        q = (query.get("q") or [""])[0].strip()
        category = (query.get("category") or [""])[0].strip()
        subcategory = (query.get("subcategory") or [""])[0].strip()
        status = (query.get("status") or [""])[0].strip()
        field = (query.get("field") or [""])[0].strip()
        value = (query.get("value") or [""])[0].strip()
        try:
            page = max(1, int((query.get("page") or ["1"])[0]))
        except ValueError:
            page = 1
        try:
            page_size = min(200, max(1, int((query.get("page_size") or ["20"])[0])))
        except ValueError:
            page_size = 20
        sort = (query.get("sort") or [""])[0].strip()
        order = (query.get("order") or ["asc" if sort == "value" else "desc"])[0].strip().lower()
        if order not in ("asc", "desc"):
            order = "asc" if sort == "value" else "desc"
        try:
            with db() as conn:
                items, total = query_components(
                    conn, q, category, status, page, page_size, sort, order,
                    subcategory, field, value,
                )
        except ValueError as exc:
            return self.json_error(400, str(exc))
        self.json_ok({"items": items, "total": total, "page": page, "page_size": page_size})

    def handle_pending(self, query):
        try:
            limit = min(200, max(1, int((query.get("limit") or ["100"])[0])))
        except ValueError:
            limit = 100
        with db() as conn:
            rows = conn.execute(
                "SELECT * FROM components WHERE status = 'registered' ORDER BY updated_at ASC, id ASC LIMIT ?",
                (limit,),
            ).fetchall()
        self.json_ok({"items": [dict(row) for row in rows], "total": len(rows)})

    def handle_watch(self, query):
        """长轮询：客户端带上本地版本号，阻塞到数据变化或超时。"""
        try:
            since = int((query.get("version") or ["-1"])[0])
        except ValueError:
            since = -1
        try:
            timeout = float((query.get("timeout") or ["25"])[0])
        except ValueError:
            timeout = 25.0
        timeout = min(60.0, max(1.0, timeout))

        deadline = time.monotonic() + timeout
        with db() as conn:
            meta = get_meta(conn)
        while meta["version"] == since:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            with VERSION_COND:
                VERSION_COND.wait(timeout=min(remaining, 1.0))
            with db() as conn:
                meta = get_meta(conn)
        self.json_ok({
            "version": meta["version"],
            "updated_at": meta["updated_at"],
            "changed": meta["version"] != since,
        })

    def handle_batch(self, payload):
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("items 不能为空")
        if len(items) > 100:
            raise ValueError("一次最多录入 100 条")
        image_name = ""
        if payload.get("image"):
            image_name = save_image_data_url(str(payload["image"]))
        created_rows = []
        errors = []
        committed = False
        try:
            with db() as conn:
                for index, raw in enumerate(items, start=1):
                    if not isinstance(raw, dict):
                        errors.append("第 %d 项格式错误" % index)
                        continue
                    try:
                        item = clean_payload(raw)
                    except ValueError as exc:
                        errors.append("第 %d 项: %s" % (index, exc))
                        continue
                    if item["part_no"] and conn.execute(
                        "SELECT 1 FROM components WHERE part_no = ?", (item["part_no"],)
                    ).fetchone():
                        errors.append("第 %d 项: 料号已存在 %s" % (index, item["part_no"]))
                        continue
                    item_id = insert_component(conn, item, bump=False, image=image_name)
                    created_rows.append(get_component(conn, item_id))
                if created_rows:
                    bump_version(conn)
            committed = True
        except Exception:
            if image_name and not committed:
                remove_image_file(image_name)
            raise
        if image_name and not created_rows:
            remove_image_file(image_name)
        if created_rows:
            notify_version_change()
        return self.json_ok({"created": len(created_rows), "errors": errors, "items": created_rows})

    def handle_review(self, item_id):
        with db() as conn:
            updated = conn.execute(
                "UPDATE components SET reviewed = 1 WHERE id = ?", (item_id,)
            ).rowcount
        if not updated:
            return self.json_error(404, "元件不存在")
        return self.json_ok({"id": item_id, "reviewed": 1})

    def handle_ignore_merge(self, payload):
        ids = []
        for raw in payload.get("ids") or []:
            try:
                ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        if not ids:
            raise ValueError("缺少记录 id")
        placeholders = ",".join("?" * len(ids))
        with db() as conn:
            conn.execute(
                "UPDATE components SET merge_target_id = 0 WHERE id IN (%s)" % placeholders,
                tuple(ids),
            )
            bump_version(conn)
        notify_version_change()
        return self.json_ok({"ignored": len(ids)})

    def handle_bulk_review(self, payload):
        ids = normalize_ids(payload)
        placeholders = ",".join("?" * len(ids))
        with db() as conn:
            updated = conn.execute(
                "UPDATE components SET reviewed = 1 WHERE id IN (%s)" % placeholders, ids
            ).rowcount
        return self.json_ok({"updated": updated})

    def _merge_component(self, conn, source_id, target_id=None):
        source = conn.execute("SELECT * FROM components WHERE id = ?", (source_id,)).fetchone()
        if not source:
            raise ValueError("元件不存在")
        if target_id is None:
            target_id = source["merge_target_id"]
        target_id = int(target_id or 0)
        if not target_id:
            raise ValueError("没有可合并的目标")
        if target_id == source_id:
            raise ValueError("不能合并到自身")
        target = conn.execute("SELECT * FROM components WHERE id = ?", (target_id,)).fetchone()
        if not target:
            conn.execute("UPDATE components SET merge_target_id = 0 WHERE id = ?", (source_id,))
            raise ValueError("合并目标已不存在")

        quantity = target["quantity"]
        if target["quantity"] is not None and source["quantity"] is not None:
            quantity = target["quantity"] + source["quantity"]
        picked = {}
        for field in (
            "brand", "source", "jlc_part_no", "package", "category", "subcategory", "value", "unit",
            "tolerance", "ratings", "parameters", "note", "location",
        ):
            picked[field] = target[field] if target[field] else source[field]
        part_no = target["part_no"]
        if not part_no and source["part_no"]:
            clash = conn.execute(
                "SELECT 1 FROM components WHERE part_no = ? AND id <> ?",
                (source["part_no"], target["id"]),
            ).fetchone()
            if not clash:
                part_no = source["part_no"]
        image = target["image"] or source["image"]
        conn.execute(
            """UPDATE components SET
               part_no = ?, name = ?, brand = ?, source = ?, model = '', jlc_part_no = ?, category = ?, subcategory = ?,
               package = ?, value = ?, unit = ?, tolerance = ?, ratings = ?, parameters = ?,
               quantity = ?, location = ?, note = ?, image = ?, reviewed = 1,
               merge_target_id = 0, updated_at = ?
               WHERE id = ?""",
            (
                part_no, target["name"] or source["name"], picked["brand"], picked["source"],
                picked["jlc_part_no"],
                picked["category"], picked["subcategory"], picked["package"], picked["value"], picked["unit"],
                picked["tolerance"], picked["ratings"], picked["parameters"], quantity, picked["location"],
                picked["note"], image, now_str(), target["id"],
            ),
        )
        conn.execute("DELETE FROM components WHERE id = ?", (source_id,))
        conn.execute(
            "UPDATE components SET merge_target_id = ? WHERE merge_target_id = ?",
            (target["id"], source_id),
        )
        return target["id"], source["image"], image

    def handle_merge(self, source_id, payload=None):
        payload = payload or {}
        fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        target_id = payload.get("target_id") or None
        image_to_delete = ""
        with db() as conn:
            target_id, source_image, target_image = self._merge_component(conn, source_id, target_id)
            apply_merge_overrides(conn, target_id, fields)
            bump_version(conn)
            row = get_component(conn, target_id)
            if source_image and source_image != target_image:
                still_used = conn.execute(
                    "SELECT 1 FROM components WHERE image = ? LIMIT 1", (source_image,)
                ).fetchone()
                if not still_used:
                    image_to_delete = source_image
        if image_to_delete:
            remove_image_file(image_to_delete)
        notify_version_change()
        return self.json_ok(row)

    def handle_merge_multi(self, payload):
        try:
            target_id = int(payload.get("target_id") or 0)
        except (TypeError, ValueError):
            target_id = 0
        if target_id <= 0:
            raise ValueError("缺少合并目标")
        raw_ids = payload.get("source_ids") or payload.get("ids")
        source_ids = [i for i in normalize_ids({"ids": raw_ids}) if i != target_id]
        if not source_ids:
            raise ValueError("请选择要合并的记录")
        fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        images_to_check = []
        with db() as conn:
            if not conn.execute("SELECT 1 FROM components WHERE id = ?", (target_id,)).fetchone():
                raise ValueError("合并目标不存在")
            for source_id in source_ids:
                _, source_image, target_image = self._merge_component(conn, source_id, target_id)
                if source_image and source_image != target_image:
                    images_to_check.append(source_image)
            apply_merge_overrides(conn, target_id, fields)
            bump_version(conn)
            row = get_component(conn, target_id)
        for image in dict.fromkeys(images_to_check):
            with db() as conn:
                still_used = conn.execute(
                    "SELECT 1 FROM components WHERE image = ? LIMIT 1", (image,)
                ).fetchone()
            if not still_used:
                remove_image_file(image)
        notify_version_change()
        return self.json_ok(row)

    def handle_bulk_merge(self, payload):
        ids = normalize_ids(payload)
        targets = []
        errors = []
        images_to_check = []
        with db() as conn:
            for source_id in ids:
                try:
                    target_id, source_image, target_image = self._merge_component(conn, source_id)
                    targets.append(target_id)
                    if source_image and source_image != target_image:
                        images_to_check.append(source_image)
                except ValueError as exc:
                    errors.append("#%d: %s" % (source_id, exc))
            if targets:
                bump_version(conn)
            rows = [get_component(conn, target_id) for target_id in dict.fromkeys(targets)]
        for image in dict.fromkeys(images_to_check):
            with db() as conn:
                still_used = conn.execute(
                    "SELECT 1 FROM components WHERE image = ? LIMIT 1", (image,)
                ).fetchone()
            if not still_used:
                remove_image_file(image)
        if targets:
            notify_version_change()
        return self.json_ok({"merged": len(targets), "errors": errors, "items": rows})

    def handle_bulk_delete(self, payload):
        ids = normalize_ids(payload)
        placeholders = ",".join("?" * len(ids))
        images = set()
        with db() as conn:
            rows = conn.execute(
                "SELECT image FROM components WHERE id IN (%s)" % placeholders, ids
            ).fetchall()
            deleted = conn.execute(
                "DELETE FROM components WHERE id IN (%s)" % placeholders, ids
            ).rowcount
            if deleted:
                conn.execute(
                    "UPDATE components SET merge_target_id = 0 WHERE merge_target_id IN (%s)" % placeholders,
                    ids,
                )
                bump_version(conn)
            for row in rows:
                if row["image"]:
                    images.add(row["image"])
        for image in images:
            with db() as conn:
                still_used = conn.execute(
                    "SELECT 1 FROM components WHERE image = ? LIMIT 1", (image,)
                ).fetchone()
            if not still_used:
                remove_image_file(image)
        if deleted:
            notify_version_change()
        return self.json_ok({"deleted": deleted})

    def handle_device_add(self, payload):
        entries = payload.get("items") if isinstance(payload.get("items"), list) else [payload]
        if not entries:
            raise ValueError("items 不能为空")
        if len(entries) > 100:
            raise ValueError("一次最多添加 100 条")
        created_rows = []
        errors = []
        with db() as conn:
            for index, raw in enumerate(entries, start=1):
                if not isinstance(raw, dict):
                    errors.append("第 %d 项格式错误" % index)
                    continue
                try:
                    item = clean_payload(raw)
                except ValueError as exc:
                    errors.append("第 %d 项: %s" % (index, exc))
                    continue
                if item["part_no"] and conn.execute(
                    "SELECT 1 FROM components WHERE part_no = ?", (item["part_no"],)
                ).fetchone():
                    errors.append("第 %d 项: 料号已存在 %s" % (index, item["part_no"]))
                    continue
                item_id = insert_component(conn, item, bump=False)
                created_rows.append(get_component(conn, item_id))
            if created_rows:
                bump_version(conn)
        if created_rows:
            notify_version_change()
        return self.json_response(201, {
            "ok": True,
            "data": {"created": len(created_rows), "errors": errors, "items": created_rows},
        })

    def handle_stock_in(self, payload):
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("items 不能为空")
        updated = []
        errors = []
        with db() as conn:
            for index, raw in enumerate(items, start=1):
                if not isinstance(raw, dict):
                    errors.append("第 %d 项格式错误" % index)
                    continue
                part_no = str(raw.get("part_no") or "").strip()
                location = str(raw.get("location") or "").strip()
                if not part_no:
                    errors.append("第 %d 项缺少料号" % index)
                    continue
                if not location:
                    errors.append("第 %d 项缺少分配位置" % index)
                    continue
                row = conn.execute("SELECT * FROM components WHERE part_no = ?", (part_no,)).fetchone()
                if not row:
                    errors.append("第 %d 项料号不存在: %s" % (index, part_no))
                    continue
                quantity = row["quantity"]
                if raw.get("quantity") not in (None, ""):
                    try:
                        quantity = int(raw["quantity"])
                    except (TypeError, ValueError):
                        errors.append("第 %d 项库存必须是整数" % index)
                        continue
                    if quantity < 0:
                        errors.append("第 %d 项库存不能为负数" % index)
                        continue
                conn.execute(
                    "UPDATE components SET status = 'stored', location = ?, quantity = ?, updated_at = ? WHERE id = ?",
                    (location[:64], quantity, now_str(), row["id"]),
                )
                updated.append(part_no)
            if updated:
                bump_version(conn)
        if updated:
            notify_version_change()
        return self.json_ok({"updated": updated, "errors": errors})

    def handle_ai_recognize(self, payload):
        if not ai_enabled():
            return self.json_error(503, "服务端未配置视觉模型，请设置 --ai-base-url / --ai-model")
        image = payload.get("image")
        if not isinstance(image, str) or not image:
            raise ValueError("缺少图片数据")
        if not re.match(r"^data:image/(png|jpe?g|webp);base64,", image):
            raise ValueError("图片格式不支持，请使用 JPG / PNG / WEBP")
        if len(image) > 9 * 1024 * 1024:
            raise ValueError("图片过大，请压缩后再试")
        hint = str(payload.get("hint") or "")[:200]
        images = preprocess_images(image)
        try:
            items = ai_recognize(images, hint)
        except ValueError as exc:
            return self.json_error(502, str(exc))
        except RuntimeError:
            return self.json_error(503, "服务端未配置视觉模型")
        return self.json_ok({"items": items, "preprocessed": images[0] is not image})

    def handle_csv_export(self):
        with db() as conn:
            meta = get_meta(conn)
            body, count = build_csv(conn)
        etag = '"v%d"' % meta["version"]

        inm = self.headers.get("If-None-Match", "")
        if inm and (etag in [part.strip() for part in inm.split(",")] or "*" in inm):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", 'attachment; filename="components.csv"')
        self.send_header("Cache-Control", "no-cache")
        self.send_header("ETag", etag)
        self.send_header("X-Data-Version", str(meta["version"]))
        self.send_header("X-Component-Count", str(count))
        try:
            ts = datetime.strptime(meta["updated_at"], "%Y-%m-%d %H:%M:%S").timestamp()
            self.send_header("Last-Modified", formatdate(ts, usegmt=True))
        except ValueError:
            pass
        self.end_headers()
        self.wfile.write(data)


def lan_addresses():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ips.add(sock.getsockname()[0])
        sock.close()
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


def main():
    global AI_BASE_URL, AI_MODEL, AI_API_KEY, AI_PREPROCESS
    parser = argparse.ArgumentParser(description="元件库管理系统服务")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址，默认 0.0.0.0（局域网可访问）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口，默认 8000")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 数据库文件路径")
    parser.add_argument("--ai-base-url", default=AI_BASE_URL, help="OpenAI 兼容接口地址，如 http://127.0.0.1:11434/v1")
    parser.add_argument("--ai-model", default=AI_MODEL, help="视觉模型名称，如 qwen2.5vl:7b")
    parser.add_argument("--ai-key", default=AI_API_KEY, help="视觉模型 API Key（本地模型可留空）")
    parser.add_argument("--no-preprocess", action="store_true", help="关闭 OpenCV 图像前处理")
    args = parser.parse_args()

    AI_BASE_URL = args.ai_base_url.strip().rstrip("/")
    AI_MODEL = args.ai_model.strip()
    AI_API_KEY = args.ai_key.strip()
    if args.no_preprocess:
        AI_PREPROCESS = False

    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    mimetypes.add_type("text/csv", ".csv")
    mimetypes.add_type("image/svg+xml", ".svg")

    init_db(args.db)
    start_job_worker()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True

    print("元件库管理系统已启动")
    print("  本机访问: http://127.0.0.1:%d" % args.port)
    if args.host == "0.0.0.0":
        for ip in lan_addresses():
            print("  局域网访问: http://%s:%d" % (ip, args.port))
    print("  CSV 下载: http://<服务器IP>:%d/api/export.csv" % args.port)
    print("  数据库文件: %s" % DB_PATH)
    print("  原图目录: %s" % IMAGE_DIR)
    if ai_enabled():
        print("  视觉识别: 已启用（模型 %s）" % AI_MODEL)
        print("  后台识别队列: 已启动")
        if cv2 is None:
            print("  图像前处理: 未安装 OpenCV，使用原图")
        elif AI_PREPROCESS:
            print("  图像前处理: OpenCV %s" % cv2.__version__)
        else:
            print("  图像前处理: 已关闭")
    else:
        print("  视觉识别: 未配置（拍照录入不可用）")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()

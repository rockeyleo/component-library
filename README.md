# 元件库管理系统（初版）

一个可部署在局域网 / 服务器上的电子元件库管理系统：

- **后端**：Python 标准库（`http.server` + `sqlite3`），零第三方依赖
- **前端**：原生 HTML / CSS / JS 管理页面，无构建步骤
- **通知**：服务端数据版本 + 长轮询 `/api/watch`，小电脑有变更才拉取 CSV
- **拍照录入**：服务端内置简单视觉 agent，可接本地 Ollama 或任意 OpenAI 兼容视觉模型
- **入库状态**：登记时不分配位置，入库时由小电脑分配位置并确认

```
        ┌────────────────────┐         ┌──────────────────────────┐
        │  浏览器管理页面     │  CRUD   │  server.py               │
        │  /  static 资源     │ ──────► │  REST API + SQLite       │
        └────────────────────┘         │  data/components.db      │
                                       └────────────┬─────────────┘
                                                    │ 长轮询 /api/watch
                                                    │ 变更后 GET /api/export.csv
                                       ┌────────────▼─────────────┐
                                       │ 小电脑 elf_client.py      │
                                       │ 版本变化时下载 CSV         │
                                       │ 入库时 POST /api/stock-in │
                                       └──────────────────────────┘
```

## 目录结构

```
component-library/
├── server.py                  # 后端服务（数据库 + API + 静态页面 + 视觉 agent）
├── static/
│   ├── index.html             # 管理页面
│   ├── styles.css
│   ├── app.js
│   └── sample_components.csv  # 示例 CSV（含待入库 / 已入库）
├── client/
│   └── elf_client.py          # 小电脑端同步脚本（仅标准库）
└── data/
    ├── components.db          # 首次运行自动创建
    └── images/                # 拍照录入保存的原图
```

## 快速开始

```bash
cd component-library
python server.py --port 8000
```

浏览器打开 `http://127.0.0.1:8000`。首次使用可点「导入 CSV」，选择
`static/sample_components.csv` 体验完整流程。

启动参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--host` | `0.0.0.0` | 监听地址，`0.0.0.0` 允许局域网访问 |
| `--port` | `8000` | 监听端口 |
| `--db` | `data/components.db` | SQLite 数据库文件路径 |
| `--ai-base-url` | 环境变量 `COMPONENT_AI_BASE_URL` | OpenAI 兼容接口地址 |
| `--ai-model` | 环境变量 `COMPONENT_AI_MODEL` | 视觉模型名称 |
| `--ai-key` | 环境变量 `COMPONENT_AI_API_KEY` | 云端模型 Key，本地模型可留空 |

## 拍照录入（视觉 agent）

前端可一次选择最多 8 张照片。提交后服务端把每张图放进后台队列，逐张调用视觉模型
识别并直接新增为「待入库」记录；页面可以关闭，结果会自动出现在列表里。提交后左下角会
常驻一个「AI 识别中 · 剩 N 张」的进度角标，识别完成后显示新增条数再自动消失。

后台新增的记录标记为「未确认」，列表用浅黄背景和「未确认」标签高亮。确认需要点击
操作列的「确认」按钮（或勾选后「批量确认」），仅点开行 / 编辑 / 查看原图不会改变确认状态。
识别内容仍可在编辑弹窗里修正。

名称会标准化：电阻/电容/电感统一用通用名；其余元件只要有型号，就用型号作为名称
（如「肖特基二极管 + SS54」→ 名称 `SS54`、大类 `二极管`、小类 `肖特基`）。类别拆成
「大类 / 小类」两个字段：大类如 `二极管`、`电容`、`MOS管`，小类挂在大类下（如
`二极管/肖特基`、`电容/陶瓷电容`），小类允许为空。值和精度只对电阻/电容/电感填写，
其它元件的这两项留空。列表有「值」「精度」「耐性」三列，非阻容感的「值/精度」保持空白。

耐性（`ratings`）用于放各类别的关键额定参数并尽量填写：电容耐压（50V）、电感耐流
（1A）、电阻功率（1/4W）、二极管反向耐压/电流等；其它规格仍放 `parameters`。

品牌单独存入 `brand`，型号会合并进名称；标签上没有料号时料号留空，不再生成 AUTO 占位。

原图随记录保存在 `data/images/`，列表中可通过「原图」按钮打开核对。同一张照片
录入多条时会共用一个图片文件；删除记录时，只有最后一条引用该图片的记录被删除后，
图片文件才会真正删除。原图上限 8MB。

提示词针对实际元件袋标签设计：

- 打印标签和手写勾选标签都适用，勾选/圈选/下划线才算选中
- 缺失、遮挡、模糊的字段一律留空；数量没标注就为空，不默认填 1
- 柜号、库位（如 `A-67-01-05`）不会被误当成料号，只写入备注
- 品牌、批次、生产日期、来源等信息统一放进备注

服务端安装了 OpenCV 时会自动做扫描式前处理：

1. 在袋面/背景中找到标签或纸片的亮色矩形区域并裁剪
2. 四点透视拉正，再按文字投影做 ±6° 去倾斜
3. 用形态学背景估计去掉阴影、反光和褶皱造成的明暗
4. 非局部均值去噪、CLAHE 增强；用滞后阈值只保留含深色笔迹的连通域，避免把袋面纹理放大成噪点
5. 同时保留一张彩色拉正图，两张一起交给模型：印刷文字用扫描件核对，手写笔迹以彩色图为准

这是轻量级的平面拉正 + 去阴影方案，能处理透视、倾斜、反光和褶皱明暗；遇到严重 3D
弯曲仍需要专门的文档去畸变模型。双图输入会略增加模型调用成本。

不安装 OpenCV 时直接使用原图，可用 `--no-preprocess` 关闭前处理：

```powershell
python -m pip install opencv-python-headless numpy
```

关闭前处理可加 `--no-preprocess`。

以本地 Ollama 为例：

```powershell
# 先确保 ollama 已拉取视觉模型，例如 qwen2.5vl:7b
python server.py --port 8000 --ai-base-url http://127.0.0.1:11434/v1 --ai-model qwen2.5vl:7b
```

也兼容 LM Studio、vLLM、OpenAI 等任何支持 `/chat/completions` 且能接收
`image_url` 的服务。例如使用 DeepSeek 的多模态模型：

```powershell
$env:COMPONENT_AI_API_KEY = "你的 API Key"
python server.py --port 8000 --ai-base-url https://api.deepseek.com/v1 --ai-model deepseek-flash
```

模型不配置时，页面会提示「拍照录入暂不可用」，其他功能不受影响。

识别只是在服务端调用你配置的模型接口；如果配置的是本地模型，图片不会离开内网。

## 元件字段

| 字段 | 说明 | CSV 列名 |
| --- | --- | --- |
| part_no | 料号，可为空；仅对非空料号保持唯一。优先取明确标注的料号，其次内部编码（如 `3114-B-C01-004`）；没有就留空，不再生成 AUTO 占位 | 料号 |
| name | 名称；电阻/电容/电感统一为这三类，其余元件有型号时直接用型号（如 SS54）；型号已合并进名称 | 名称 |
| brand | 品牌/厂家，如 `TOSHIBA`、`厚声` | 品牌 |
| source | 来源/供应商，如 `优信`、`欧贝顿`、`立创` | 来源 |
| model | 已合并进名称，不再单独维护（CSV 列保留兼容，通常为空） | 型号 |
| category | 大类，如 `电容` / `二极管` / `MOS管` / `集成电路` | 类别 |
| subcategory | 小类，挂在某个大类下，如 `陶瓷电容` / `肖特基` / `N沟道` / `电源管理`；允许为空 | 小类 |
| package | 封装，如 `0603`、`SOT-23-5`、`SOIC-8`、`SMA`、`3225-4p`、`CASE-D-7343` | 封装 |
| value | 值，如 `56.2K`、`100n`、`4R7` | 值 |
| unit | 单位，如 `Ω`、`F`、`H` | 单位 |
| tolerance | 公差/精度，如 `1%`、`5%`（不写 ± 前缀） | 公差（±5% 会归一为 5%） |
| ratings | 耐性/额定参数，如 `50V`、`1A`、`1/4W`、`40V 3A` | 耐性 |
| jlc_part_no | 嘉立创编号，`C` + 数字，可为空 | 嘉立创编号 |
| parameters | 其它参数（耐压、功率、介质等） | 参数 |
| quantity | 库存数量，可为空（标签未标注） | 库存 |
| location | 存放位置，仅入库后由小电脑分配 | 位置 |
| status | `registered` 待入库 / `stored` 已入库 | 状态（待入库 / 已入库） |
| note | 备注 | 备注 |
| reviewed | `1` 已人工确认 / `0` 识别后未确认 | — |

规则：**仅登记**的元件位置为空；改为**已入库**时必须填写位置。库存可以为空，
表示数量未确认，不计入缺货统计。任何写操作都会让数据版本号 +1。

### 疑似重复与合并

新增记录时会按「料号」或「名称 + 封装 + 值 + 单位 + 公差」判断是否与库存已有器件重复。
命中时重复的两条记录都会显示「疑似重复」标签，并各附「合并」「忽略」按钮，由人工确认，
不会自动合并；点「忽略」只清除这对重复提示，两条记录都会保留。

合并的行为：数量默认相加；目标记录缺失的字段用来源记录补齐；保留目标的存放位置与状态；
目标没有原图时继承来源原图；目标标记为已确认；删除来源记录，并把引用它的
`merge_target_id` 指向目标记录。

除疑似重复项外，任意两条及以上记录都可以合并：勾选后点「合并」。合并窗口按信息量
（最长）把记录从多到少排列，不再区分目标 / 来源；对于取值不同的字段，可逐项选择保留
哪个值，或选「自定义…」填写新值；库存可选合计、取第一条或自定义。确认后一次性完成合并。

### 批量操作与排序

列表支持勾选行（表头可全选当前页），选中后出现批量操作栏：批量确认、合并
（任选两条及以上，合并规则统一，疑似重复仅作提示）、批量删除。任意表头（料号、名称、类别、封装、值、精度、耐性、库存、
状态、位置、更新时间）都可点击排序，依次在升序 ↑ / 降序 ↓ / 取消排序之间循环切换。
「值」列按单位分组、组内按数值大小排序，支持 `4R7`、`2N2`、`56.2K` 这类写法；无法解析为
数值的记录排在数值之后并按字典序排列（类似 Excel 的排序习惯）。

值和公差除独立列外，还会以小字显示在名称下方，便于快速核对。大类、小类、封装、单位、
公差、耐性在新增 / 编辑表单中改为下拉框选择；选择大类后小类下拉会自动刷新，也可以不选小类。
选项列表通过单独的「选项管理」页（`/options`）维护：大类按父子结构展示，可在每个大类下
独立添加 / 删除小类，删除大类会一并删除其小类。封装也按常用规格整理，同样可在选项管理页增删。
该列表也会在调用视觉模型时附加到提示词里，让模型优先使用统一用词。公差会统一去掉 ± / +-
前缀（如 ±5%、+-5% 都归一为 5%），并与维护的精度选项匹配；AI 识别和 CSV/接口导入都会做
同样归一。拍照录入入口位于顶部工具栏「+ 新增元件」旁，点击打开独立的拍照窗口。

列表筛选改为「栏目 + 种类」：先选栏目（大类、小类、封装、单位、精度、耐性、状态），
再选该栏目维护的种类；栏目选「库存」时改为填数字精确匹配。关键词搜索仍会匹配所有文本字段。
表格里的大类 / 小类标签可直接点击筛选，筛选中的标签会高亮，再点一次同一标签或点工具栏
「取消筛选」即可恢复全部记录。点击「疑似重复」标签会进入重复组筛选，只显示与该条记录
重复的条目（同样支持高亮、再点取消和「取消筛选」）。
新增 / 编辑弹窗中的「参数」与「备注」合并为「参数 / 备注」一个输入框，保存时统一写入
`parameters`（旧 `note` 内容在打开时一并显示）。

CSV 导入支持中英文表头（如 `part_no`、`pn`、`qty`、`品牌`），按非空料号新增或更新；
料号为空的记录会直接新增，无法按料号匹配。没有「状态」列时按是否有位置推断。
文件需为 UTF-8 编码。结构化字段（嘉立创编号、值、单位、公差、品牌、耐性、来源）追加在 CSV 末尾，
旧客户端按列号读取时不受影响。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/components?q=&field=&value=&sort=value&order=asc&page=&page_size=` | 分页查询，`field` 支持 category/subcategory/package/unit/tolerance/ratings/status/quantity，另有 `field=duplicate&value=<记录id>` 只返回该重复组，`sort=value` 按值排序；旧参数 `category`/`subcategory`/`status` 仍兼容 |
| GET | `/api/components/{id}` | 查询单条元件详情 |
| POST | `/api/components` | 新增元件 |
| PUT | `/api/components/{id}` | 修改元件 |
| DELETE | `/api/components/{id}` | 删除元件 |
| POST | `/api/components/batch` | 批量新增（可带 `image` 原图） |
| POST | `/api/components/bulk-review` | 批量确认，body：`{"ids":[...]}` |
| POST | `/api/components/ignore-merge` | 忽略疑似重复，body：`{"ids":[a,b]}`，只清除这对标记 |
| POST | `/api/components/{id}/merge` | 合并到目标器件，body 可选 `{"target_id":N,"fields":{...}}` |
| POST | `/api/components/merge` | 任意合并，body：`{"target_id":N,"source_ids":[...],"fields":{...}}` |
| POST | `/api/components/bulk-merge` | 批量合并疑似重复项，body：`{"ids":[...]}` |
| POST | `/api/components/bulk-delete` | 批量删除，body：`{"ids":[...]}` |
| POST | `/api/device/components` | 元件库终端添加条目，单条或 `{"items":[...]}` 批量 |
| POST | `/api/components/{id}/review` | 标记为已人工确认（不改变数据版本） |
| GET | `/api/images/{filename}` | 获取拍照录入的原图 |
| POST | `/api/import` | 导入 CSV，body：`{"csv": "...CSV 文本..."}` |
| GET | `/api/export.csv` | 导出全量 CSV（带 ETag / Last-Modified） |
| GET | `/api/version` | 当前数据版本、更新时间和元件数量 |
| GET | `/api/watch?version=N&timeout=25` | 长轮询等待数据变更 |
| GET | `/api/pending?limit=100` | 查询待入库（仅登记）的元件 |
| POST | `/api/stock-in` | 小电脑分配位置并确认入库 |
| GET | `/api/stats` | 总数、已入库、待入库、缺货数 |
| GET | `/api/categories` | 类别列表 |
| GET | `/api/options` | 下拉选项列表（大类数组 / 小类按大类分组 / 封装 / 单位 / 精度 / 耐性） |
| POST | `/api/options` | 新增选项，body：`{"kind":"category","value":"霍尔传感器"}`；小类需带父类：`{"kind":"subcategory","value":"霍尔","parent":"传感器"}` |
| DELETE | `/api/options` | 删除选项，body：`{"kind":"category","value":"霍尔传感器"}`；删除小类带 `parent`，删除大类会级联删除其小类 |
| GET | `/api/ai/status` | 视觉模型是否启用 |
| POST | `/api/ai/recognize` | 同步图片识别，body：`{"image": "data:image/...", "hint": "可选"}` |
| POST | `/api/ai/jobs` | 提交后台识别，body：`{"image": "data:image/...", "hint": "可选"}`，返回 `job_id` |
| GET | `/api/ai/jobs/{id}` | 查询后台任务状态、新增条数和错误 |

元件库终端（小电脑）可以直接添加条目，默认状态为「待入库」、已确认，并触发数据版本变更：

```bash
curl -X POST http://192.168.1.10:8000/api/device/components \
  -H "Content-Type: application/json" \
  -d '{"part_no":"3114-B-C01-004","name":"TB6612FNG","brand":"TOSHIBA","package":"SSOP-24-208mil","jlc_part_no":"C88224","quantity":3}'
```

批量添加时把单条对象换成 `{"items":[ ... ]}`，单次最多 100 条；料号重复的条目会跳过并返回错误列表。

## 变更通知与小电脑拉取

`elf_client.py` 启动后先同步一次，然后带上本地版本号请求
`/api/watch?version=N&timeout=25`。服务端有写操作时立即唤醒等待线程返回新版本，
客户端再带 `If-None-Match` 拉取 CSV；若 25 秒无变化则返回 `changed=false` 并重连。
整个过程是普通 HTTP 长轮询，不需要开放小电脑端口，也不需要 MQTT / WebSocket。

```bash
# 常驻（推荐）
python3 elf_client.py --server http://192.168.1.10:8000 --out /opt/parts/components.csv

# 单次（cron）
python3 elf_client.py --server http://192.168.1.10:8000 --out /opt/parts/components.csv --once

# 网络受限，退回定时轮询
python3 elf_client.py --server http://192.168.1.10:8000 --out /opt/parts/components.csv --poll --interval 60
```

systemd 常驻示例（`/etc/systemd/system/parts-sync.service`）：

```ini
[Unit]
Description=Component Library CSV Sync
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 /opt/parts/elf_client.py --server http://192.168.1.10:8000 --out /opt/parts/components.csv
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

## 入库流程（位置由小电脑分配）

1. 网页端新增 / 拍照录入，状态为「待入库」，不填位置。
2. 小电脑查询待入库清单：

   ```bash
   curl http://192.168.1.10:8000/api/pending
   ```

3. 小电脑分配货位后确认入库（可同时校正数量）：

   ```bash
   curl -X POST http://192.168.1.10:8000/api/stock-in \
        -H "Content-Type: application/json" \
        -d '{"items":[{"part_no":"R-0603-1K","location":"A1-03","quantity":1500}]}'
   ```

4. 入库成功后数据版本变化，网页刷新可见「已入库 + 位置」，其他小电脑的长轮询也会立即收到通知。

## 部署提示

- 服务默认监听 `0.0.0.0`，Windows 首次运行需在防火墙放行端口（如 8000）。
- 初版未做登录鉴权，入库接口也没有鉴权，建议仅在内网使用；公网部署请在
  Nginx 等反向代理后增加认证并启用 HTTPS。
- 数据都在 `data/components.db`（含 `-wal` / `-shm`），原图在 `data/images/`，
  备份时一并复制或先停服务。
- 旧版本数据库启动时会自动补充 `status` 列（有位置的记录标记为已入库）。

## 后续可扩展

- 登录与角色权限、操作审计，入库接口 token
- 出入库流水、低库存提醒
- 图片 / 数据手册链接、BOM 管理
- 按类别导出、增量 CSV

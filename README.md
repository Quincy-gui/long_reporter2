# 研序 · CRO 长报告工作台

单机测试版。TSP 的 PK 报告可直接从空模板和项目文件夹生成 Word，MS 和 DMPK 仍可走逐章复核流程。只在受控电脑上处理已获准的项目副本。

## TSP 的 PK 报告直接出稿

安装 [基础依赖](longreport/README.md#在-windows-上启动) 后，在根目录运行 `.\start-longreport.ps1`，打开 [本机工作台](http://127.0.0.1:18088/)。规则取数无需配置 AI。已有环境请先停止旧进程，用更新后的代码启动，再刷新页面。

1. 在首页点击 **TSP · PK 报告直接出稿**。首次选择「新建空模板」，上传一份参考 DOCX，点击「保存空模板」。每份模板都有独立的 `blank.docx` 和 `mapping.json`，页面显示本机保存目录。建库后可用 Word 修改空模板。
2. 选择「直接生成」，选择包含 `Provantis`、`方案` 等子目录的**单个项目根文件夹**，点击「生成并下载 Word」。无需逐项、逐章或整份审批。计划留空不报缺项，歧义和缺件不阻断其他位置出稿。
3. 生成的是**未审核稿**。需要定位来源时展开「取数出处和保存位置」。[查看目录示例、映射修改和当前边界](longreport/README.md#tsp-的-pk-模板与规则)。请勿把模板、规则副本或输出目录放回资料文件夹。

**真实资料必须留在单位批准的环境内。** 未创建本地配置时，四项 AI 功能默认关闭。请勿将开发机的公网模型配置、密钥或项目文件带入代码仓库。数据库会保留原始文件、草稿、取证及审批记录，未加密。请使用受控账户和目录，限制本机访问，按单位要求清理数据。审批使用模拟身份，导出文件只用于测试与人工复核。

## 内网快速开启四项 AI

只需编辑仓库根目录的 **`config.local.json`**。新装请用[四项全开示例](config.intranet.example.json)，已有配置请保留端口、数据库等设置，逐项修改下表中的字段。[基础示例](config.example.json)仍默认全关。不需要 MySQL、Milvus 或 Docker。已安装依赖时可[直接填写配置](#2-复制配置并填入内网参数)。

### 1. 准备运行环境

在仓库根目录打开 PowerShell，建议使用 64 位 Python 3.12。已有可用的 `.venv` 时跳过创建。基础依赖和 BGE 依赖都要安装。已有单位内部软件源时执行以下命令。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r longreport\requirements.txt -r longreport\requirements-bge.txt
```

<details>
<summary>完全离线的电脑如何安装</summary>

在获准下载依赖、与目标机 Windows 架构及 Python 版本相同的电脑上准备 wheels。下面的命令涵盖基础和 BGE 依赖。

```powershell
py -3.12 -m pip download --only-binary=:all: -d wheels -r longreport\requirements.txt -r longreport\requirements-bge.txt
```

将 `wheels` 按单位规定带到内网仓库根目录，在内网电脑上执行以下命令。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --no-index --find-links .\wheels -r longreport\requirements.txt -r longreport\requirements-bge.txt
```

模型权重、分词器、Tesseract 程序和语言包要另外准备。示例使用 CPU，选择 GPU 时需要安装与设备适配的 PyTorch。

</details>

### 2. 复制配置并填入内网参数

下列命令只在本地配置不存在时复制模板。已经启动的工作台先用 Ctrl+C 停止。请用 UTF-8 保存 JSON，不要写注释或多余逗号。已有配置若指定了 `python_path`，启动脚本会优先使用该解释器，请确认依赖安装在同一环境中。

```powershell
if (-not (Test-Path -LiteralPath .\config.local.json)) {
    Copy-Item -LiteralPath .\config.intranet.example.json -Destination .\config.local.json
}
notepad.exe .\config.local.json
```

| 功能 | 开关设为 `true` | 需要填什么 |
| --- | --- | --- |
| LLM 模型辅助 | `llm.enabled` | 把 `llm.base_url` 改成批准的内网网关根地址，`llm.model` 填网关部署的模型 ID。需要鉴权时将密钥填入 `llm.api_key`，无需写 `Bearer` |
| Embedding 向量检索 | `embedding.enabled` | `embedding.model_path` 指向 BGE-M3 完整模型目录，示例为 `runtime/ai/bge-m3` |
| Reranker 候选重排 | `reranker.enabled` | `reranker.model_path` 指向 BGE-Reranker-Large 完整模型目录，示例为 `runtime/ai/bge-reranker-large` |
| OCR 图片识字 | `ocr.enabled` | `ocr.executable` 指向本机的 `tesseract.exe`，示例为 `runtime/ai/tesseract/tesseract.exe`。语言 `chi_sim+eng` 需要简中和英文语言包 |

**模型和 OCR 已在电脑上时无需复制。** 直接填实际路径，例如 `D:/models/bge-m3`。相对路径从仓库根目录算起。两个 BGE 目录各自要包含模型配置、权重和分词器。Tesseract 要保留运行库及 `tessdata` 中的 `chi_sim.traineddata` 和 `eng.traineddata`。按示例路径放好文件时，只需要修改网关地址、模型 ID 及可选密钥。

**网关地址**使用 OpenAI 兼容的 Chat Completions 服务。假设完整请求地址为 `https://model.intranet.example/v1/chat/completions`，只填 `https://model.intranet.example/v1`，程序会自动追加 `/chat/completions`。示例域名不能直接用。网关实际连接的地址必须为本机或程序允许的内网地址。AI 取证、补查还要求网关和模型支持工具调用。真实资料禁止使用 DeepSeek 官方公网接口。

### 3. 检查配置并启动

```powershell
.\start-longreport.ps1 -CheckConfig
```

默认端口下应看到以下输出。「本机或内网」只表示配置中的目标类型，仍需核对实际网关地址。若显示「DeepSeek 官方公网」，请先更换为获批内网网关，再导入真实资料。

```text
配置已读取，端口 18088。启用项 llm、embedding、reranker、ocr。未发起模型请求。
模型请求目标为本机或内网。
```

```powershell
.\start-longreport.ps1
```

访问[本机工作台](http://127.0.0.1:18088/)，点击右上角「配置状态」，核对四项均为「已启用」。自定义端口以控制台为准。修改配置后要重启服务并刷新网页。

如果电脑禁止运行 `.ps1` 脚本，直接用下面两条命令完成同样的检查和启动，无需改变系统执行策略。

```powershell
.\.venv\Scripts\python.exe -B -m longreport --check-config
.\.venv\Scripts\python.exe -B -m longreport
```

### 4. 先用模拟资料验证实际调用

`-CheckConfig` 检查配置格式、路径和依赖是否存在，不会请求网关、加载模型权重或验证 OCR 语言包。页面「配置状态」仅显示启动时读取的开关。开启四项后，各项仍按需运行。

可用两份虚构的 Word 文件做首次验证。参考报告里写“采样频率：待核对”，资料里写“Sampling rate: 5 Hz”并插入一张有清晰印刷文字的图片。新建普通报告并生成该章，用这个未匹配的字段依次验证下表中的功能，验证期间先不要保存修改。

| 验证项 | 在工作台操作 | 预期结果 |
| --- | --- | --- |
| LLM | 在无候选、无冲突的普通中英文字段点「处理」，选「AI 补查」后确认查找 | 正常时可返回对应候选。若工具调用失败，请核对接口、模型 ID、鉴权和工具调用能力 |
| Embedding 与 Reranker | 在普通文字的「处理」或「调整」中选「本地语义查找」，输入 `Sampling 频率`，点「查找来源」 | 返回候选且没有降级提示。首次需加载两个模型，重排没有单独的按钮。出现「已改用关键词查找」时检查模型目录、设备和 BGE 依赖 |
| OCR | 在无冲突的普通文字项选「选图识字」，点「查找图片」再点「识别此图」 | 可对照原图核对中英文。语言包报错时，用实际路径执行 `& './runtime/ai/tesseract/tesseract.exe' --list-langs`，确认有 `chi_sim` 和 `eng` |

缺少某个组件时，可将对应的 `enabled` 设为 `false`，重启后先测其余功能。没有内网网关时可单独关闭 LLM。仅需基础取数、图表、审批和导出时，按[基础安装步骤](longreport/README.md#在-windows-上启动)运行即可。

默认数据库为 `runtime/longreport/reports.sqlite3`。首次导入前建议给不同盲测项目设置独立的 `database.path`。本机配置中的密钥以明文保存，请限制文件访问，不要上传到 Git。

## 盲测顺序

1. 由独立同事保管本次人工终稿和预设问题清单。新建报告时只上传另一项目的参考 DOCX 和本次项目原始资料。先用一个项目，首次测试不发布共享规则。
2. 逐章生成并保存初次草稿和自检结果，再核对来源文件、页码、工作表、行列、组别、采样时间和单位。单独记录系统首次发现的问题与人工后续纠正。
3. 留空逐项说明原因，冲突需查清依据。导出后在目标电脑上检查 Word 的字体、分页、附录原图、图号、说明和注释。复杂 PDF 页面、PPT 组合图、表格与图片内部数据需要人工核实。
4. 再由同事揭盲，对照原终稿分别记录正确、误填、遗漏、误报和漏报。核实后的规则先用独立项目回放。

详见[操作手册和功能限制](longreport/README.md)。仓库不包含模型权重、OCR 运行库、业务资料、密钥或数据库。离线回归测试使用合成样本，可执行 `.\.venv\Scripts\python.exe -B -m unittest discover -s longreport/tests`。

# 玄瞳 MetaEye

MetaEye 把摄像头录像自动整理成本地行人图库。上传一张照片，选定时间范围，就能查看相似行人出现的机位和时段，点开原始画面核对。

[使用指南](docs/MetaEye使用指南.md) · [离线 PDF](docs/MetaEye使用指南.pdf) · [摄像头配置与开发导航](docs/摄像头图库.md) · [导入历史录像](docs/轨迹回溯.md) · [训练与评测](#训练与评测)

## 启动工作台

环境已配置好时，双击 `启动玄瞳网页.cmd` 或在项目根目录运行 `.\start-web.ps1`，打开[本机工作台](http://127.0.0.1:8765/)。

<details>
<summary>首次安装或更换 Python 环境（Windows）</summary>

在项目根目录打开 PowerShell。以下示例使用 Python 3.12 和 CPU。如需 GPU，按 [PyTorch 安装说明](https://pytorch.org/get-started/previous-versions/)选择对应的 CUDA 版本。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-web.txt -r requirements-web-cpu.txt
.\start-web.ps1
```

已有其他环境时，用 `.\start-web.ps1 -PythonExe "解释器路径"` 指定 Python。首次检测行人时会下载 SSDLite 权重。

</details>

**准备比对模型。** 从[流程验证版发布页](https://github.com/markjenny-guitou/MetaEye-Baseline/releases/tag/pipeline-test-model-v1)下载配套的 `inference.onnx` 和 `inference.json`，放入 `runs/trajectory_encoder/`。使用 CUDA 比对还需同版 `checkpoint_last.pt`。工作台默认自动选择设备，也可在高级设置里指定 CPU 或 GPU。

## 从录像到查人

1. **开始采集。** 在「设备管理」填写摄像头信息和机位编号，点「开始采集」。单独打开预览不会录像，关闭网页后采集仍会继续。结束时点「停止采集」。
2. **查看图库。** 在「行人图库」选择「摄像头录像图库」。第一页自动更新缩略图、机位、拍摄时间和累计张数。同一个人多次经过，可能留下多张图。
3. **按图查找。** 在「行人检索」上传照片，选择「摄像头录像图库」和时段，点「开始检索」。默认查最近 10 分钟，演示历史录像时可选「最近可查时段」。
4. **核对结果。** 点开候选，在「轨迹追溯」查看起止时间和带框原帧。找不到记录时，先看时间轴上该时段是否已建库。

行人图和对应整帧默认保留 **30 天**，完整录像默认保留 **3 天**，可在「设备管理」分别调整。比对权重未就绪时可以先攒图，之后再[补算特征](docs/摄像头图库.md)。手动截图、静态图库和记录导出见[网页使用说明](webapp/README.md)。

## 训练与评测

项目使用 RegDB 训练无监督可见光与红外行人检索模型。训练入口为 `main.py`，数据集和权重需单独下载。

| 方法 | 配置 |
|---|---|
| ADCA + TransReID（默认） | `configs/regdb_laptop.json` |
| [RAHSM 复现版](docs/RAHSM复现说明.md) | `configs/rahsm_regdb_laptop.json` |

**验证范围。** 基线在 RegDB 上完成了两轮短程训练和双向评测，RAHSM 用合成数据检查了公式、梯度、阶段切换和断点恢复。正式精度需在 10 组划分上分别训练、评测并求平均。

<details>
<summary>安装训练环境与下载数据（Windows + CUDA 12.8）</summary>

已配置相同环境可直接执行最后三条下载命令。需要代理时，在下载命令后追加 `--proxy http://127.0.0.1:实际端口`。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cu128
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\fetch_assets.py sources
.\.venv\Scripts\python.exe scripts\fetch_assets.py weights
.\.venv\Scripts\python.exe scripts\fetch_assets.py regdb
```

RegDB 压缩包位于 `data/downloads/RegDB.zip`，解压目录为 `data/RegDB`。

</details>

### 开始运行

在项目根目录打开 PowerShell。新实验使用独立输出目录，继续已有实验时用 `--resume` 并保持配置一致。

```powershell
# 检查 Python、CUDA、显卡、权重和数据是否就绪
.\.venv\Scripts\python.exe main.py doctor

# 检查 10 组划分、可见光与红外身份对应及全部图片能否打开
.\.venv\Scripts\python.exe main.py validate-data --verify-images

# 检查评测公式、聚类距离与采样器
.\.venv\Scripts\python.exe scripts\verify_core.py

# 检查 RAHSM 公式与训练流程
.\.venv\Scripts\python.exe scripts\verify_rahsm.py

# 短程验证。独立保存，包含单模态训练和 CMA 两个阶段
.\.venv\Scripts\python.exe main.py train --epochs 2 --warmup-epochs 1 --iterations 5 --output runs\my_pipeline_check
.\.venv\Scripts\python.exe main.py evaluate --checkpoint runs\my_pipeline_check\checkpoint_last.pt

# 正式起跑配置。第 1 组划分、种子 1，50 轮，每轮 400 次更新
.\.venv\Scripts\python.exe main.py train

# 中断后继续同一次训练，配置必须与保存的配置相同
.\.venv\Scripts\python.exe main.py train --resume runs\regdb_trial1_seed1\checkpoint_last.pt

# 评测固定的最后一轮权重，同时导出两种模态图库特征
.\.venv\Scripts\python.exe main.py evaluate --checkpoint runs\regdb_trial1_seed1\checkpoint_last.pt
```

换划分时指定新目录，例如 `main.py train --trial 2 --output runs/regdb_trial2_seed1`。

<details>
<summary>训练参数与短程运行记录</summary>

默认输入 288×144，每批两种模态各 8 张（4 个伪身份，每人 2 张），加上可见光增强视图共 24 张。启用 AMP 与梯度检查点。显存不足时可将 `batch_size`、`feature_batch_size` 分别调至 4、8，并记录调整。

2026-11-16 的短程训练每轮更新 5 次，覆盖单模态和 CMA 阶段。RTX 5060 Laptop GPU（8 GB）峰值训练显存约 1.59 GiB，结果见 `runs/regdb_pipeline_check`。

</details>

<details>
<summary>训练代码与每轮流程</summary>

| 文件 | 作用 |
|---|---|
| `configs/regdb_laptop.json` | 数据位置、轮次、批量、聚类、温度与记忆更新参数 |
| `main.py` | 命令行入口 |
| `metaeye/data.py` | 原始划分校验、图像增强、伪身份均衡采样 |
| `metaeye/model.py` | 加载官方 TransReID、ImageNet 初始化、BNNeck 和特征归一化 |
| `metaeye/clustering.py` | k-reciprocal Jaccard、DBSCAN 和跨模态记忆聚合 CMA |
| `metaeye/rahsm.py` | RAHSM 共享标签、CHP、KHN、PTS、RACL 损失与模态均值更新 |
| `metaeye/training.py` | 两阶段训练、对比损失、动量更新、日志和断点 |
| `metaeye/evaluation.py` | 特征提取、RegDB 双向 Rank-1/mAP/mINP、图库特征导出 |
| `third_party` | 固定版本的官方源码与原许可证，版本记录见 `sources.json` |

**基线每轮流程**

1. 从可见光与红外训练图像分别提取特征。
2. 用 k-reciprocal Jaccard 距离和 DBSCAN 分别生成伪标签，排除离群点。
3. 从簇均值初始化两套记忆库。前 30 轮分别学习，第 31 轮起启用 ADCA 的 CMA 聚合。
4. 采样伪身份均衡的批次，计算两种模态的记忆对比损失，反向传播并更新模型与记忆库。
5. 保存本轮模型、优化器、调度器、AMP 状态、伪标签和日志。

真实身份标签用于划分完整性检查和测试评测。训练数据集返回聚类伪标签，损失、采样和 CMA 使用这些伪标签。RegDB 的训练和测试标签各自从 0 开始重新编号，划分泄漏检查以原始身份文件夹核对。

</details>

### 输出文件

- `checkpoint_last.pt` 保存模型、优化器等状态，采用临时文件写完后替换。
- `config.json` 保存实际使用的配置。
- `training.jsonl` 记录损失、簇数、离群点、CMA 匹配数、耗时和峰值显存。
- `pseudo_labels_latest.npz` 与 `cma_pairs_latest.json` 保存最近一轮伪标签和 CMA 关联。
- `metrics.json` 由评测命令生成，记录双向 Rank-1、mAP、mINP，数值为 0—1。
- `gallery_features.pt` 由评测命令生成，包含可见光和红外特征、图片路径、测试标签和模型关联信息。

<details>
<summary>论文材料自动归档</summary>

每次恢复、重试和评测独立归档。根目录的 `latest` 文件用于快速读取。

| 目录 | 保存内容 |
|---|---|
| `provenance/run_*/` | 配置、环境、源码快照、权重校验值、数据划分和样本顺序 |
| `epochs/epoch_轮次_*/` | 特征、伪标签、簇中心、CMA 关联、逐步损失、学习率、AMP 跳步、耗时和显存 |
| `evaluations/evaluation_*/` | 固定权重与 SHA-256、配置、双向指标、图库特征、逐查询 AP、INP、排名、Top-20 和 CMC 曲线 |

每轮特征约 12 MB，单模态阶段末和训练末各归档一份 `checkpoint.pt`（约 0.69 GB）。RAHSM 另存共享标签、身份与子簇中心、实际 K 值、λ 轨迹和最后一批难样本。早期两轮短跑缺少首轮伪标签和逐步日志。

</details>

## 与论文和上游实现的差异

- **模型。** 用 TransReID 的共享 ViT、BNNeck 和归一化特征替换 ADCA 的 ResNet，关闭 SIE、JPM 和身份分类头。保留双视图、独立模态记忆库、CMA 配对投票与动量更新。
- **近邻搜索。** Windows 下用 CPU 精确近邻替代 GPU FAISS，沿用 Jaccard 编码。CMA 并列票的排序可能与上游不同。
- **训练。** 参考 RAHSM 第 2.2 节，使用 SGD 训练 50 轮，前 30 轮单模态，批量小于论文设置。官方 ADCA 使用 Adam，阶段安排也不同。RAHSM 配置在跨模态阶段使用共享标签与 RACL。

## 数据和源码来源

- ADCA 官方仓库为 https://github.com/yangbincv/ADCA ，固定到 `8d0a8cb3e74ec3383ebe9f528ae229d7c6bbdab9`，MIT 许可。
- TransReID 官方仓库为 https://github.com/damo-cv/TransReID ，固定到 `dec55046fcdfadee14e2c28e2df89305d8f7557a`，MIT 许可。只将旧 `torch._six` 导入改为 `collections.abc`。
- ImageNet 权重采用 TransReID README 推荐的 `jx_vit_base_p16_224-80ecf9dd.pth`，下载时校验 SHA-256 前缀。
- RegDB 下载链接来自 HiCMD 作者仓库 https://github.com/bismex/HiCMD#training-and-testing ，文件来源和校验值见 `data/regdb_source.json`。使用数据及发表成果应遵守原数据库的使用条件并引用 Nguyen 等的论文 https://doi.org/10.3390/s17030605 。
- PyTorch 安装依据 https://pytorch.org/get-started/previous-versions/ 。

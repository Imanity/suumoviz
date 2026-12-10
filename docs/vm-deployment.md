# VM 版部署与运维

VM 版在 `main` 上开发和部署。原 GitHub Pages 的代码冻结在 `pages-stable` 分支：`main` 上的 `daily.yml`、
`pages.yml` 只负责调度，抓取和构建都检出 `pages-stable`，`data` 分支写入流程保持原样。`main` 上的改动
（包括 `suumoviz.parse`、`fetch`、`rotation` 等共享模块）不会影响 Pages；Pages 的修补以 PR 提交到 `pages-stable`。
CI 同时验证两套前端构建和 Linux 部署回滚测试。新入口为 `python -m suumoviz.vm` 和
`npm run build:vm`。新版地图文件在 `web/vm-public/`，不会被原 Pages 构建复制或发布。

## 数据与功能

- 东京、神奈川、埼玉、千叶：VM 自己抓取，不读取 `data` 分支，Pages 的工作流停摆或延迟不影响 VM。
  只抓列表页，不访问详情页，不下载照片；全局至少 5 秒请求间隔、robots 检查、403/429/验证码停机及 24/72 小时冷却。
- 买房：四类房屋，100 条/页，7 天轮转，约 284 次请求/天。东京的买房列表页 Pages 与 VM 各抓一次，互不依赖。
- 租房（2026-12-11 起）：`/chintai/{都县}/sc_…/?pc=50&po1=17`（50 栋/页、按住所排序），14 天轮转，约 310 次请求/天。
  区市町村页的件数是广告数，页数从列表页的分页读取；没见过的区市町村先抓第 1 页得到页数，第二天起按轮转排期。
  SUUMO 已把同一房间的多条广告合并成一行；房间以详情链接中的 `jnc_` 编号识别（广告编号 `bc` 会在经纪公司之间轮换，不用）。
  租金为月租金加管理费、共益费。
- 任务按日期、地区、类别、市区、页码持久化，成功页不重复抓；每页通过质量检查后在单个事务中更新 SQLite。
- 数据库只保存统计需要的字段：在售集合 `stock` 每套一行（价格/租金、面积、户型、建成年月、所在最细区域、
  首次/最近出现日期和最近一次调价），不存名称、地址、链接、交通和单条房源的历史；下架 30 天后删除。
- 每次采集结束重写当天的区域快照 `snapshots`：每个丁目（或定位到的最细区域）一行，内含区域内每套房 13 字节的
  价格、面积、户型、建成月和变化标记。保留的快照相隔一周，最新一份随每天采集更新。
- 地图、区域统计、排行和走势在查询时从快照按户型、面积、房龄筛选后计算均值和中位数（中位数不能由分区结果合并）。
  公网只提供区域聚合，不提供单条房源、原始数据库或写入 API；价格指标至少 3 个样本才显示。
- 价格与面积使用挂牌下限；只有单一价格且单一面积的房源计入每 m² 单价。户型含多个选项的房源匹配其中任一项。
  缺少某字段时不满足对应筛选。
- “近 7 天变化”按房源计：快照日前 7 天内首次出现、调价、重新上架或确认下架的套数。变动日期是发现日期。
- 在售按一轮加一天内出现过计算（买房 8 天、租房 15 天）。下架需两轮加一天未出现，且期间几乎每天采集成功
  （买房 15 天/13 次，租房 29 天/27 次）。
- 走势从所选地区均完成一轮轮转并过宽限期的日期开始；首轮期间不把新增地区的样本接到旧曲线上。

## 当前 VM

- 主机：`ssh gcp`，`instance-tangrj`，`asia-northeast1-b`。
- 项目：`gcloud-project-516219`；网络 `default`。
- 公网入口：`http://35.189.153.229:8080/`（2026-12-11 验证）。实例使用临时外部 IP，停止/启动后会变化：
  2026-12-09 14:06 UTC 实例重启后由 `34.104.224.80` 变为现地址。建议在 GCP 将其保留为静态 IP
  （VM 自带账号没有 Compute 权限，需要用有权限的账号操作）；地址变化后同步更新本文、README 和 `deploy.sh`。
  SSH 别名 `gcp` 直连同一地址。
- Nginx：新增 `/etc/nginx/conf.d/suumoviz-vm.conf`，仅监听 8080；不改 80/443 的已有站点。
- Python API：`127.0.0.1:8766`，不直接对外暴露。
- 程序：`/opt/suumoviz/current` → 带时间戳的 `releases/`；每个 release 自带 `.venv`，依赖可随代码回滚。
- `/opt/suumoviz/venv` 仅用作 pip 安装工具；运行依赖从 `pyproject.toml` 读取并安装到新 release 的 `.venv`，无需在每次部署重建 pip/setuptools。
- 数据：`/var/lib/suumoviz/suumoviz.sqlite`。原东京同步用的 `/var/lib/suumoviz/tokyo-source`（约 82 MB）
  已不再使用，确认切换稳定后可以删除。
- 独立系统账号 `suumoviz`，无交互登录；服务限制文件写入范围、内存和 CPU 优先级。

## 本地构建与发布

日常发布：合入 `main` 不会发布 GitHub Pages；Pages 只随每日任务或手动运行 Pages 工作流发布，代码取自
`pages-stable`。VM 在现有 `https://35.189.153.229/` 控制台展开 SuumoViz，选择“部署”，版本默认 `main`；也可填已推送的分支、标签或完整提交号。
可通过 SSH 触发同一流程：

```bash
ssh gcp '/usr/local/bin/suumoviz-deploy main'
```

`deploy.sh` 固定从 `https://github.com/Imanity/suumoviz.git` 拉取，使用独立的
`/home/imanity14/apps/suumoviz/build` 检出，保留开发目录不动。依赖锁文件变化时运行 `npm ci`，
随后运行前端测试、`npm run build:vm`、打包和安装。部署锁阻止并发发布，构建前要求至少 768 MiB 可用磁盘；
Node 堆限制 320 MiB，控制台任务另受现有 CPU/内存限制。构建阶段旧版继续服务，失败不会切换。

安装先创建新 release 和 Python 环境，以临时本机端口启动候选 API，验证数据库元数据查询和前端资产。
随后等待现有数据库写入任务完成（最多 10 分钟），持有写入锁期间更新配置、原子切换 `current`、重启 API 并重载 Nginx。
主页、JS/CSS 及元数据 API 检查通过才报告成功；失败恢复旧链接、Python 环境和配置，并重启旧 API。
保留当前与前一个 release，健康发布后清理更早的 release。数据库不替换、不回滚，也不在发布时主动触发采集。
数据库结构变更在安装时由新版本的 `python -m suumoviz.vm migrate` 完成（持有写入锁，先于候选 API 检查），
并保持上一版本仍能读取；不要依赖代码回滚来撤销数据库迁移。

安装成功会更新固定命令 `/usr/local/bin/suumoviz-deploy`，并在已有 Remote Dashboard 中登记部署入口。
控制台操作日志保留实际拉取的完整提交号，部署不推送 Git、不调用 Pages 工作流。

以下本地构建和上传方式仍可用于首次安装或恢复：

需要 Python 3.12+、Node 22+。生产环境已验证 Python 3.14 和 lxml 6.2.1，Node 仅在本地构建时需要。

```bash
python -m pip install -e '.[dev]'
python -m pytest
cd web
npm ci
npm test
npm run build:vm
cd ..
```

首次安装可以不带种子库：安装器创建空库，采集逐日填充。也可以附加一份关闭连接、checkpoint 后的一致性备份恢复数据：

```bash
python tools/package_vm.py --out tmp/suumoviz-vm.tar.gz --seed tmp/seed.sqlite
```

后续升级不要附加种子库，安装脚本不会覆盖已有数据库：

```bash
python tools/package_vm.py --out tmp/suumoviz-vm.tar.gz
scp tmp/suumoviz-vm.tar.gz gcp:/home/imanity14/suumoviz-vm.tar.gz
scp deploy/vm/install.sh gcp:/home/imanity14/suumoviz-vm-install.sh
ssh gcp 'sudo bash /home/imanity14/suumoviz-vm-install.sh /home/imanity14/suumoviz-vm.tar.gz'
```

脚本先验证新 release，再切换 `current`、重启 API、检查 HTTP 健康；失败恢复上一版。不重启正在运行的采集任务，不写 GitHub。

本地预览：另开终端运行 `python -m suumoviz.vm --db <数据库路径> serve`，再运行
`npm --prefix web run dev:vm`，访问输出的地址。

## GCP 公网规则

VM 自带账号缺少 Compute OAuth scope，不能自行修改云端防火墙。用有权限的账号在 Cloud Shell 执行：

```bash
gcloud compute instances add-tags instance-tangrj --project=gcloud-project-516219 --zone=asia-northeast1-b --tags=suumoviz-web
gcloud compute firewall-rules create allow-suumoviz-web-8080 --project=gcloud-project-516219 --network=default --direction=INGRESS --action=ALLOW --rules=tcp:8080 --source-ranges=0.0.0.0/0 --target-tags=suumoviz-web
```

如果同名规则已存在，先查看并更新已有规则。只把 `suumoviz-web` 标签加到目标实例。
未放通时，可临时 `ssh -N -L 18080:127.0.0.1:8080 gcp`，访问 `http://127.0.0.1:18080/` 验证。

## 调度、备份与检查

| 服务 | 调度 | 内容 |
|---|---|---|
| `suumoviz-api` | 开机运行 | 只读聚合 API；历史查询与即时查询隔离，客户端断开即取消 SQL |
| `suumoviz-crawl.timer` | 每天 00:35 JST，03:05 JST 补跑 | 买房：四都县当天槽位，约 284 次请求/24 分钟（上限 500 次/55 分钟），逐页 checkpoint；补跑只抓未成功的页，当天已全部完成则不发请求 |
| `suumoviz-rent.timer` | 每天 01:50 JST，04:20 JST 补跑 | 租房：14 天轮转，约 335 次请求/28 分钟（上限 650 次/60 分钟）；首日先抓每个区市町村第 1 页（约 205 页）得到页数 |
| `suumoviz-backup.timer` | 每天 05:35 JST | SQLite backup API 一致性备份，保留最近两天 |

各任务相隔 75 分钟，长于采集的时间上限（买房 55 分钟、租房 60 分钟），正常情况下不会互相等待；所有运行都在同一个日本日期内，补跑能接上当天的轮转槽位。
三个写入任务共用 `flock`：两个采集等待锁（最多 45 分钟），备份拿不到锁则跳过当天。API 使用 WAL 读取事务。备份位于同一 VM，只能应对误操作；需要额外配置异机备份
才能覆盖整盘/实例丢失。启动盘已扩到约 20 GB（2026-12-11 剩余约 11 GB），采集前低于 500 MiB 会停止，
备份也会检查可用空间。定期检查磁盘。

```bash
ssh gcp 'systemctl list-timers --all | grep suumoviz'
ssh gcp 'systemctl status suumoviz-api suumoviz-crawl suumoviz-rent --no-pager'
ssh gcp 'sudo journalctl -u suumoviz-crawl -n 20 --no-pager'
ssh gcp 'sudo journalctl -u suumoviz-rent -n 20 --no-pager'
ssh gcp 'curl -fsS http://127.0.0.1:8080/api/health'
ssh gcp 'sudo systemctl start suumoviz-crawl.service'       # 同日续跑，成功页不会重抓
ssh gcp 'sudo systemctl start suumoviz-rent.service'
ssh gcp 'sudo systemctl start suumoviz-backup.service'
```

采集被拦时会持久化冷却并退出 2；部分失败退出 1。systemd/journal 会记录失败，页面保留上次可用数据。
不自动重试突破冷却，不把故障解释成下架。服务状态与日志已接入下述 Remote Dashboard；独立通知报警渠道尚未配置。

## Remote Dashboard 监控接入

2026-12-09 已在现有控制台 `https://35.189.153.229/` 登记 `suumoviz` 项目。
配置片段保存于 `deploy/vm/dashboard-project.json`，合并到 VM 的
`/etc/remote-dashboard/projects.json` 的 `projects` 数组，保留其他项目配置。
配置更新前备份，更新后运行 `sudo /usr/local/libexec/remote-dashboard-helper validate`。
Dashboard 每 5 秒读取配置，无需重启 Dashboard、SuumoViz 或正在运行的采集任务。

- 主服务为 `suumoviz-api.service`，显示存活状态、重启次数、CPU/内存历史（面板保留 7 天）和日志。
- 关联买房采集、租房采集、SQLite 备份的三组 `.service`/`.timer`，显示最近结果、退出码、定时器调度和各自日志。
- 关联 `nginx.service`；HTTP 检查使用 `http://127.0.0.1:8080/api/meta`，验证 Nginx、API 和 SQLite 元数据查询链路。
- 已启用 `restart` 和 `deploy`，部署脚本为 `/usr/local/bin/suumoviz-deploy`，默认版本 `main`；项目 owner 使用现有管理员 `imanity14` 执行构建，业务服务仍以 `suumoviz` 运行。没有为 Dashboard 增加通用 sudo 权限。
- 面板主图统计 API 服务的资源；采集/备份作为关联任务展示状态和日志，不合计到 API 的资源曲线。
- 当前面板从 Git 检出或 `package.json` 读取版本，SuumoViz 使用 release 产物，因此版本栏可能显示未知；实际提交在 `/opt/suumoviz/current/release.json`。
- HTTP 成功表示当前查询可用，不代表采集数据新鲜。覆盖进度与观测日期查看 SuumoViz 页面；采集失败查看关联任务状态和日志。

发布失败由安装器自动回滚。手动恢复较旧版本时，可在控制台“部署”中填写完整提交号，重新构建并通过同样的健康检查。
回滚数据前停三个写入任务，使用一致性备份替换数据库，再恢复任务；不要直接复制仍在写入中的 WAL 数据库。

## 精简存储与租房（2026-12-11）

- 发布时 `migrate` 把旧表 `listings`、`versions`、`events` 换算成在售集合和每周快照（11-20、11-27、12-04 及当天），
  旧表保留，回滚到上一版本仍可运行（但旧表不再更新）。换算结果与旧 API 逐区一致。
- 确认新版本正常后，停采集、存档并删除旧表（存档为 gzip 压缩的 SQLite，含旧表和运行记录）：

  ```bash
  ssh gcp 'sudo systemctl stop suumoviz-crawl.timer suumoviz-rent.timer suumoviz-backup.timer'
  ssh gcp 'sudo -u suumoviz env PYTHONPATH=/opt/suumoviz/current/src flock /var/lib/suumoviz/writer.lock \
    /opt/suumoviz/current/.venv/bin/python -m suumoviz.vm --db /var/lib/suumoviz/suumoviz.sqlite \
    drop-legacy --archive /var/lib/suumoviz/archive/legacy-20261211.sqlite.gz'
  ssh gcp 'sudo systemctl start suumoviz-crawl.timer suumoviz-rent.timer suumoviz-backup.timer'
  ```

  在迁移后的库副本上演练：约 3 秒，库从约 200 MB 降到约 35 MB，存档约 34 MB；重复执行不会覆盖已有存档。
  删除旧表后，回滚到 2026-12-11 以前的版本会得到空的旧表，不要再回滚到那些版本。
- 去掉的筛选：总价、土地面积、步行、线路、车站、近 7 天变动类型；`import-tokyo`/`sync-tokyo` 命令一并移除。

## 东京切换（2026-12-11）

- 切换前手动运行最后一次东京同步，导入 `data` 分支的最新提交及 Pages 的轮转偏移量。
- 部署时安装器在写入锁内停用并删除 `suumoviz-tokyo-sync.timer/.service`；发布失败回滚时恢复这两个文件和原来的启用状态。
- 采集服务改为 `--prefectures tokyo,kanagawa,saitama,chiba`。切换当天若定时采集已经跑过三县，可手动启动一次采集，
  三县已成功的页不会重抓，只补东京当天的槽位。

## 首轮验证（2026-12-09）

- 原 GitHub 数据导入 86,551 条东京记录，最新中古公寓在售统计 37,900 条，与原统计相同。
- 新三县当天 165 页全部通过质量门槛：178 请求，14 分 48 秒，CPU 约 14.3 秒，内存峰值约 109 MiB。
- 组合筛选在 VM 上约 1.5 秒，示例历史查询约 8–11 秒；旧请求取消不会占满即时查询并发。
- 178 项 Python 测试、16 项前端测试通过；原版与 VM 版分开构建。
- 首日 165 页的实际条数与预期逐页一致。实时库通过 `PRAGMA quick_check`，手动一致性备份成功。
- 原 Pages 和每日采集工作流保持原样；主分支 CI 新增 VM 构建与部署检查，Pages 仍发布 `web/dist`。
- 公网首页、健康检查、四地区 API、组合筛选和历史查询均已验证；原 GitHub Pages 返回 200。

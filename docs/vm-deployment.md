# VM 版部署与运维

VM 版与原 GitHub Pages 独立：原 `daily.yml`、`pages.yml`、`main` 分支、`data` 分支写入流程均保持原样。
默认 `suumoviz daily/build` 与 `npm run build` 仍供原站使用。新入口为 `python -m suumoviz.vm` 和
`npm run build:vm`。新版地图文件在 `web/vm-public/`，不会被原 Pages 构建复制或发布。

## 数据与功能

- 东京：从公开 `data` 分支只读同步，保留现有采集及历史，不重复抓取东京。
- 神奈川、埼玉、千叶：VM 每天按 7 天轮转抓取列表页；不访问详情页，不下载照片。
- 使用原有 100 条/页规则、全局至少 5 秒请求间隔、robots 检查、403/429/验证码停机及 24/72 小时冷却。
- 任务按日期、地区、类别、市区、页码持久化，成功页不重复抓；每页通过质量检查后在单个事务中更新 SQLite。
- SQLite WAL 保存房源、字段版本、价格/上下架事件、任务、区域件数和运行状态。字段未变时仅更新最后出现日期。
- 公网只提供区域聚合，不提供单条房源、原始数据库或写入 API；价格指标至少 3 个样本才显示。
- 支持地区、市区、房型、总价、建筑/专有面积、土地面积、户型、房龄、步行、线路、车站及近 7 天变动组合筛选。
- 房源范围的价格与面积使用挂牌下限。缺少某字段时不满足对应筛选。车站为列表中的主要交通信息。
- 区市町村→町→丁目地图、区域统计、排行、历史曲线、收录/涨跌价/上下架与字段变化分析由查询 API 动态计算。
- 新区域前 7 天为渐进覆盖的样本，页面显示实际完成天数。变动日期是发现日期，不是市场实际发生日期。
- 历史走势从所选地区均完成一轮且积累 9 天观测的共同日期开始；首轮期间不把新增地区的样本接到东京旧曲线上。
- 在售统计按最近 9 天观测推算，与原站口径一致。下架事件仍需至少 15 天未出现且有 13 次成功运行。
- 东京旧历史的价格可由事件重建，其他字段沿用旧数据中最新可得属性；不伪造历史缺失字段。

## 当前 VM

- 主机：`ssh gcp`，`instance-tangrj`，`asia-northeast1-b`。
- 项目：`gcloud-project-516219`；网络 `default`。
- 公网入口：`http://34.104.224.80:8080/`（2026-12-09 已放通并验证）。
- Nginx：新增 `/etc/nginx/conf.d/suumoviz-vm.conf`，仅监听 8080；不改 80/443 的已有站点。
- Python API：`127.0.0.1:8766`，不直接对外暴露。
- 程序：`/opt/suumoviz/current` → 带时间戳的 `releases/`；运行环境 `/opt/suumoviz/venv`。
- 数据：`/var/lib/suumoviz/suumoviz.sqlite`；只读东京镜像 `/var/lib/suumoviz/tokyo-source`。
- 独立系统账号 `suumoviz`，无交互登录；服务限制文件写入范围、内存和 CPU 优先级。

## 本地构建与发布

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

首次安装先取现有 `data` 分支到独立目录，再导入一个关闭连接、checkpoint 后的种子数据库：

```bash
git clone --single-branch --branch data --depth 1 https://github.com/Imanity/suumoviz.git tmp/tokyo-data
python -m suumoviz.vm --db tmp/seed.sqlite import-tokyo --data-dir tmp/tokyo-data
python tools/package_vm.py --out tmp/suumoviz-vm.tar.gz --seed tmp/seed.sqlite
```

后续升级不要附加种子库，安装脚本不会覆盖已有数据库：

```bash
python tools/package_vm.py --out tmp/suumoviz-vm.tar.gz
scp tmp/suumoviz-vm.tar.gz gcp:/home/imanity14/suumoviz-vm.tar.gz
scp deploy/vm/install.sh gcp:/home/imanity14/suumoviz-vm-install.sh
ssh gcp 'sudo sh /home/imanity14/suumoviz-vm-install.sh /home/imanity14/suumoviz-vm.tar.gz'
```

脚本创建新 release、切换 `current`、验证并 reload Nginx、重启 API；不重启正在运行的采集任务，不写 GitHub。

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
| `suumoviz-crawl.timer` | 每天 03:35 JST | 新三县当天槽位，最多 500 次请求/55 分钟，逐页 checkpoint |
| `suumoviz-tokyo-sync.timer` | 每小时 | fetch 公开 data 分支；提交未变化则跳过导入 |
| `suumoviz-backup.timer` | 每天 06:20 JST | SQLite backup API 一致性备份，保留最近两天 |

三个写入任务共用 `flock`，API 使用 WAL 读取事务。备份位于同一 VM，只能应对误操作；需要额外配置异机备份
才能覆盖整盘/实例丢失。当前 10 GB 启动盘余量有限，采集前低于 500 MiB 会停止，备份也会检查可用空间。
建议后续扩到 30 GB 或挂独立数据盘，定期检查磁盘。

```bash
ssh gcp 'systemctl list-timers --all | grep suumoviz'
ssh gcp 'systemctl status suumoviz-api suumoviz-crawl --no-pager'
ssh gcp 'sudo journalctl -u suumoviz-crawl -n 20 --no-pager'
ssh gcp 'curl -fsS http://127.0.0.1:8080/api/health'
ssh gcp 'sudo systemctl start suumoviz-crawl.service'       # 同日续跑，成功页不会重抓
ssh gcp 'sudo systemctl start suumoviz-tokyo-sync.service'
ssh gcp 'sudo systemctl start suumoviz-backup.service'
```

采集被拦时会持久化冷却并退出 2；部分失败退出 1。systemd/journal 会记录失败，页面保留上次可用数据。
不自动重试突破冷却，不把故障解释成下架。服务状态与日志已接入下述 Remote Dashboard；独立通知报警渠道尚未配置。

## Remote Dashboard 监控接入

2026-12-09 已在现有控制台 `https://34.104.224.80/` 登记 `suumoviz` 项目。
配置片段保存于 `deploy/vm/dashboard-project.json`，合并到 VM 的
`/etc/remote-dashboard/projects.json` 的 `projects` 数组，保留其他项目配置。
配置更新前备份，更新后运行 `sudo /usr/local/libexec/remote-dashboard-helper validate`。
Dashboard 每 5 秒读取配置，无需重启 Dashboard、SuumoViz 或正在运行的采集任务。

- 主服务为 `suumoviz-api.service`，显示存活状态、重启次数、CPU/内存历史（面板保留 7 天）和日志。
- 关联采集、东京同步、SQLite 备份的三组 `.service`/`.timer`，显示最近结果、退出码、定时器调度和各自日志。
- 关联 `nginx.service`；HTTP 检查使用 `http://127.0.0.1:8080/api/meta`，验证 Nginx、API 和 SQLite 元数据查询链路。
- 本次只登记监视和日志读取（`actions: []`）；现有打包发布、调度、GitHub Pages 与 CI 触发条件保持原样。
- 面板主图统计 API 服务的资源；采集/同步/备份作为关联任务展示状态和日志，不合计到 API 的资源曲线。
- 当前面板从 Git 检出或 `package.json` 读取版本，SuumoViz 使用 release 产物，因此版本栏可能显示未知；实际提交在 `/opt/suumoviz/current/release.json`。
- HTTP 成功表示当前查询可用，不代表采集数据新鲜。覆盖进度与观测日期查看 SuumoViz 页面；采集失败查看关联任务状态和日志。

回滚代码：把 `/opt/suumoviz/current` 链接切回上一个 release，重启 `suumoviz-api` 并 reload Nginx。
回滚数据前停三个写入任务，使用一致性备份替换数据库，再恢复任务；不要直接复制仍在写入中的 WAL 数据库。

## 首轮验证（2026-12-09）

- 原 GitHub 数据导入 86,551 条东京记录，最新中古公寓在售统计 37,900 条，与原统计相同。
- 新三县当天 165 页全部通过质量门槛：178 请求，14 分 48 秒，CPU 约 14.3 秒，内存峰值约 109 MiB。
- 组合筛选在 VM 上约 1.5 秒，示例历史查询约 8–11 秒；旧请求取消不会占满即时查询并发。
- 178 项 Python 测试、16 项前端测试通过；原版与 VM 版分开构建。
- 首日 165 页的实际条数与预期逐页一致。实时库通过 `PRAGMA quick_check`，手动一致性备份成功。
- 原 GitHub workflow 文件未修改，原 `main` 及 Pages 发布不切换到这个分支。
- 公网首页、健康检查、四地区 API、组合筛选和历史查询均已验证；原 GitHub Pages 返回 200。

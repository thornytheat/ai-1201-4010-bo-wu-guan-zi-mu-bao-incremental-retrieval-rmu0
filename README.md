> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 博物馆字幕包增量检索

博物馆展映档案员处理馆内展映节目按语种和媒介区分的字幕包。服务产出标出许可期限与时间码同步状态的可播放字幕清单。
[请求与发布契约](docs/SPEC.md) · [规则和退化场景](docs/DEPTH.md)

## 本地演示

```sh
PYTHONPATH=src python3 -m captionshelf.cli demo
python3 -m unittest
```

演示在临时数据库中执行正常决策、业务变更、退化决策与回滚。`diagnostics` 包含来源版本、过滤原因和排序证据。

## 展前核片清单

策展人把几部片的线索放进同一次请求，服务产出一张容量受限的核片清单（M7，详见 [请求与发布契约](docs/SPEC.md#展前核片清单) 与 [运行边界](docs/DEPTH.md#m7-核片清单边界)）：

```sh
PYTHONPATH=src python3 -m captionshelf.cli checklist sample_data/checklist_request.json
curl -s http://127.0.0.1:18219/checklists \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer field-demo-local' \
  -d @sample_data/checklist_request.json
```

清单先为每部合格的片保留一个主名额，再把剩余名额按证据分配给同名候选（每片可配 `same_name_extra_cap`），其余候选带原因保留在 `alternates`；线索之间独立计算，改一部片不影响其他片的入围资格。线索写明 `archive_no`（字幕档案号）时锁定该档案项，绝不拿别的包顶替。同一 `order_no` 馆藏换版后重试仍返回首次签发的原单，不新增核片单；`GET /checklists?order_no=...` 可取回原单。

## HTTP 服务

```sh
docker compose up -d --build --wait
curl http://127.0.0.1:18219/healthz
curl http://127.0.0.1:18219/routes
```

Compose 使用固定时钟的演示档案，端口只绑定本机。演示请求和变更数据位于 `sample_data/screen_captions.json`。
决策端点是 `POST /playback`。在本地演示中可用 `Authorization: Bearer field-demo-local`。
接入真实数据时直接启动 `python3 -m captionshelf.api --db state/decisions.sqlite`，通过环境变量配置运营端与读取端身份，按《请求与发布契约》导入档案。

## 连续操作

`cli seed` 写入初始示例，`cli publish FILE` 发布增量，`cli versions` 查看切换历史。
`cli playback FILE` 执行在线决策，`cli checklist FILE` 编制多片展前核片清单（支持单号幂等重放），`cli inspect FILE` 查看分模块证据，`cli rollback FILE` 恢复历史快照。
`FILE` 支持 `-` 作为标准输入。CLI 命令通过 `PYTHONPATH=src python3 -m captionshelf.cli` 调用。

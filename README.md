# peatbriq · 泥炭压砖燃料台

**所属领域**：其它垂类  
**子方向**：泥炭·压砖结批与热值检定发运

贯通湿基采掘登记 → 晾晒含水采集 → 压砖机次结批 → 热值检定出证 → 垛码入库 → 发运扣垛吨。

## 技术栈

- FastAPI + SQLite（环境变量 `PEATBRIQ_DB`，默认 `data/peatbriq.db`）
- Vue 3 CDN（顶栏导航）+ 静态多页 + 原生 JS 表单，泥炭褐/苔藓绿英雄区
- Docker 单服务，宿主机端口 **13440**

## 演示账号

| 工号 | 口令 | 角色 |
| --- | --- | --- |
| `briquer` | `peat-demo` | 压砖工（可写） |
| `viewer` | `peat-demo` | 只读巡察 |

## 一键起（交付）

```bash
cd projects/30-peatbriq
docker compose up -d --build
```

浏览器打开 http://localhost:13440/login.html

## 本机开发 / 测试

```bash
cd projects/30-peatbriq
pip install -r requirements.txt
uvicorn app:app --reload --port 13440
pytest -q
python scripts/loc_count.py
```

## 业务不变量

1. 采掘塘未核清湿吨 → 禁止挂晾晒架次  
2. 晾晒架未收杆 → 禁止接入压砖机次  
3. 机次未结批 → 禁止出具**正式**热值证（影子证可试算）  
4. 无合格正式热值证 → 禁止垛入库与发运扣吨  
5. 外置氧弹热量计 / 含水快测仪默认为空桩，须联机或手工录入并留痕
6. **停机检修牌未摘 → 禁止开启该机台正式压砖机次**（peatbriq-15）。校验与机次落库同事务，
   牌未摘则整笔开启失败、正式机次行不增；同一机台的开启请求经「检修开机次锁」串行化，
   争用双开至多一条成功。

## 后端模块（≥5）

`cut_flow` `dry_flow` `press_batch_flow` `calorific_flow` `stack_flow` `ship_flow`  
`calorimeter_stub` `moisture_stub` · `store` `identity` `mutex` `policy` · `peat_rules` `domain_ref`  
`maint_plate_flow`（挂牌 / 摘牌）`maint_log_flow`（机修台账）

## 前端视图（≥3）

总览、湿基采掘、晾晒含水、机次结批、检修挂牌、机修台账、热值检定、垛码入库、发运扣垛、外置空桩（10 页）

## 事故钉存与争用复现（peatbriq-15）

- 种子 `fixtures/seed.json` 保留 `JX-15-A` 停机检修牌挂在 `BRK-03`（未摘），并对已播种库幂等补写
  （`store.ensure_incident_plate`），事故现场不会被「洗白」。
- 分测：`tests/pb_f15_maint_batch.py`（牌未摘拒绝落库 / 摘牌后放行）、
  `tests/pb_f15_mirage_batch.py`（假已摘牌、假可开、假机次在跑）、
  `tests/pb_f15_race_maint.py`（争用双开双成、摘牌与开次争用）。
- 争用脚本：

```bash
python scripts/race_pb_f15_maint.py   # 打印 double-open / pull-vs-open，PASS 退出码 0
```
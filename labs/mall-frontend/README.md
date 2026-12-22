# 云 Mall 前端实战项目（云栖生活）

本目录是「腾讯云 Mall 前端开发工程师」认证的实战沙盘：虚构客户云栖生活，六关递进，每关交产出物 + 代码，按四维判据过关。

## 目录

```
项目手册.md          六关任务书（先读这个）
课件校准表.md        三份考纲权重 + 课件原话锚点
data/               样例数据（门店/商品/装修/券/边界用例），由 tools/gen_mall_data.py 生成
miniapp/            小程序骨架（Taro4 + TS），关 3 在这里改
admin/              管理端骨架（Umi + Dva + tea-component/TDesign），关 4 在这里改
tools/gen_mall_data.py   重新生成 data/
tools/check_mall.py      自检：规范 + TODO 进度 + 文档完整度
```

## 快速开始

```bash
python3 tools/gen_mall_data.py      # 生成/重置样例数据
python3 tools/check_mall.py         # 自检，FAIL 必须先修
```

小程序与管理端的依赖不用装（本地只写代码 + 自检），真正起服务时按各自 package.json 的 commands 执行。

## 规矩

- 分支 `feat/mall-<关号>-<简述>`，只允许 `git pull --rebase`，禁 rebase 其他场景。
- 一次提交一件事，禁带无关改动。
- 埋点方案不许自己定，先提方案再改代码。

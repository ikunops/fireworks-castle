# 焰火幻城（Fireworks Castle）· 纯代码版 + 独立管理台

FPV 穿越机飞越月夜城堡、烟花在天空绽放的 Three.js 单文件网页，以及配套的独立管理控制台源码。

> 分支说明：`main` 保留 v20 原版画面；`v2` 为 AgX 调色 / 真实材质与植被升级版。两个分支共用同一套管理台交互、默认配置与完整录制功能。

## 目录

```text
.
├─ fireworks-castle-fpv.html      # 纯代码网页版（Three.js 0.170 + CSS + GLSL，单文件）
├─ vendor/three.bundle.js         # 本地化的 Three.js 与 addons 打包（同源加载，无 CDN 依赖）
├─ vendor/mp4-muxer.mjs           # 浏览器端 MP4 封装（完整录制走 WebCodecs 离线逐帧渲染，免实时掉帧）
└─ console/                       # 独立管理台（不依赖第三方库）
   ├─ admin.html                  # 控制台前端页面
   ├─ server.py                   # 控制台后端（Python 3 标准库，默认端口 18084）
   ├─ default-config.json         # 默认配置（文字/烟花参数）
   ├─ bootstrap.py                # 首次部署：生成 auth.json 与 secret.key
   └─ deploy/
      ├─ fireworks-admin.service  # systemd 服务单元
      └─ nginx-fireworks.conf     # 静态站 + 只读配置接口 nginx 配置
```

## 网页版

`fireworks-castle-fpv.html` 依赖同目录的 `vendor/three.bundle.js` 与远程字体（Noto Serif/Sans SC），通过 HTTP 打开即可：

```powershell
python -m http.server 8080
# 浏览器打开 http://localhost:8080/fireworks-castle-fpv.html
```

页面运行时会从 `PUBLIC_URL/fireworks-config.json` 读取管理台发布的配置（文字、烟花参数）；拉取失败时使用页面内置默认参数。

- 文字烟花每行最多 24 个字，每个字一发礼花；管理台在字数增加时会自动等比加宽整行（自动上限 560），也可手动改宽度 W / 高度 H / 纵深 Z。
- 「录视频」自动录制完整一轮演出（从 FPV 穿梭、拉远到压轴烟花定格）并在结束后自动保存：优先用 WebCodecs H.264 + `vendor/mp4-muxer.mjs` 逐帧离线渲染并输出固定 60fps 的 1080p MP4（不依赖实时帧率，不会因卡顿掉帧）；浏览器不支持时降级为实时 `MediaRecorder`，同样播完一轮自动停止。截图仍为最长边 2560 的 PNG。

## 管理台

- 运行环境：Python 3.6+，只用标准库。
- 默认路径（与 `server.py` 顶部常量一致）：程序与配置放在 `/opt/fireworks-admin/`，发布的配置写入 `/var/www/fireworks/fireworks-config.json`。
- `auth.json`（管理员密码哈希）与 `secret.key`（会话签名密钥）属于敏感文件，**不纳入版本库**（见 `.gitignore`）。首次部署执行：

```bash
cd /opt/fireworks-admin
python3 bootstrap.py --password '设置一个强密码'
```

- 部署文件映射：`console/server.py → /opt/fireworks-admin/server.py`、`console/admin.html → /opt/fireworks-admin/admin.html`、`console/default-config.json → /opt/fireworks-admin/default-config.json`；`vendor/three.bundle.js`、`vendor/mp4-muxer.mjs` 以及页面文件 → `/var/www/fireworks/` 对应目录；`deploy/fireworks-admin.service → /etc/systemd/system/fireworks-admin.service`；`deploy/nginx-fireworks.conf` 交给 nginx 网关加载。
- 修改管理员密码可通过登录后的 `/api/password` 接口完成。

## 说明

`blender-fireworks-castle/` 是后续的 Blender 造型实验（L0–L7 Grand 与粒子烟花视频），体积很大，暂不纳入本次提交。

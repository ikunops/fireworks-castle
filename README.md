# 焰火幻城（Fireworks Castle）· 纯代码版 + 独立管理台

FPV 穿越机飞越月夜城堡、烟花在天空绽放的 Three.js 单文件网页，以及配套的独立管理控制台源码。

> 分支说明：`main` 保留 v20 原版画面；`v2` 为 AgX 调色 / 真实材质与植被升级版。两个分支共用同一套管理台交互、默认配置与完整录制功能。

## 目录

```text
.
├─ fireworks-castle-fpv.html      # 纯代码网页版（Three.js 0.170 + CSS + GLSL，单文件）
├─ vendor/three.bundle.js         # 本地化的 Three.js 与 addons 打包（同源加载，无 CDN 依赖）
├─ vendor/mp4-muxer.js           # 浏览器端 MP4 封装（完整录制走 WebCodecs 离线逐帧渲染，免实时掉帧）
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

- 文字烟花每行最多 24 个字，每个字一发礼花；页面按 `每字格 = min(W ÷ 字数, H)` 等比排字并居中，任何字数与宽高组合都不会把字形拉宽或压扁；管理台在字数增减时会自动对称调整宽度（自然字号受 560 上限约束，删字会收回多余宽度），改高度 H 时匹配的宽度也会联动缩放。
- 全景镜头会按当前最宽的启用文字行自适应 FOV（按定格阶段最紧的推近/微摆机位计算，左右各留约 7% 安全区）：默认 236 宽的 `2027` 在 52° 构图不变；13 字 560 宽等长行在 1480×900、1920×1080 等视口会平滑放宽视野（约 65°/61°），首尾字不再贴边或被裁；极端窄屏超长行 FOV 到上限后再自动收窄该行。
- 每行文字有「燃放方式」开关：**一轮齐放（默认）**把整行所有字压缩在约 0.9 秒内先后炸开，落位后一起停留约 12 秒再淡出，适合 12~24 字长句（不会出现后面的字还没出来、前面的字已经散了）；**逐字自调**保留原来的 `gap` 逐字依次炸开、每字亮约 8.4 秒，字间间隔仍可手动调整。旧配置没有 `mode` 字段时按默认「一轮齐放」归一化并重排起始秒。
- 多行文字支持「出场顺序」：每行「出场节奏」里直接选第几个放，或用文字面板顶部的顺序摘要查看；改顺序、改燃放方式、改字数、改字间间隔或增删/启停行时，管理台会按顺序把各行起始秒自动重排（首行保持最早开场，后续行接在上一行最后一个字炸开后 0.46s；齐放时上一行占用 0.9 秒、逐字自调时为 `(字数-1) × gap`），也可再手动微调某行的起始秒（上限 60s）。
- 「录视频」自动录制完整一轮演出（从 FPV 穿梭、拉远到压轴烟花定格）并在结束后自动保存：用 WebCodecs H.264 + `vendor/mp4-muxer.js` 逐帧离线渲染并输出固定 60fps 的 1080p 标准 MP4（带完整时长索引与关键帧表，可拖动进度条、可导入剪辑软件；不依赖实时帧率，不会因卡顿掉帧；编码用 quality 模式 + 18Mbps CBR，关键帧只放在前段高速穿梭期，慢镜头定格阶段不插 IDR，避免成片出现周期性的清晰度脉冲）。注意 WebCodecs 只在安全上下文可用：管理台是局域网 HTTP 地址时，里面的 HTTPS 预览 iframe 会继承非安全状态（没有 `VideoEncoder`），此时点「录视频」会自动打开一个顶层 HTTPS 高清录制小窗（`?rec=1&ar=landscape|portrait`，自动按横竖屏锁定 16:9 / 9:16 标准分辨率），由小窗逐帧离线渲染并通过 `postMessage` 把标准 MP4 回传给管理台保存，完成后自动关闭；录制期间管理台预览区显示进度遮罩。已移除实时 `MediaRecorder` 降级，不再产出没有总时长/索引、播放器显示 00:00 且不能拖动的 fragmented MP4。截图仍为最长边 2560 的 PNG。

## 管理台

- 运行环境：Python 3.6+，只用标准库。
- 默认路径（与 `server.py` 顶部常量一致）：程序与配置放在 `/opt/fireworks-admin/`，发布的配置写入 `/var/www/fireworks/fireworks-config.json`。
- `auth.json`（管理员密码哈希）与 `secret.key`（会话签名密钥）属于敏感文件，**不纳入版本库**（见 `.gitignore`）。首次部署执行：

```bash
cd /opt/fireworks-admin
python3 bootstrap.py --password '设置一个强密码'
```

- 部署文件映射：`console/server.py → /opt/fireworks-admin/server.py`、`console/admin.html → /opt/fireworks-admin/admin.html`、`console/default-config.json → /opt/fireworks-admin/default-config.json`；`vendor/three.bundle.js`、`vendor/mp4-muxer.js` 以及页面文件 → `/var/www/fireworks/` 对应目录；`deploy/fireworks-admin.service → /etc/systemd/system/fireworks-admin.service`；`deploy/nginx-fireworks.conf` 交给 nginx 网关加载。
- 修改管理员密码可通过登录后的 `/api/password` 接口完成。

## 说明

`blender-fireworks-castle/` 是后续的 Blender 造型实验（L0–L7 Grand 与粒子烟花视频），体积很大，暂不纳入本次提交。

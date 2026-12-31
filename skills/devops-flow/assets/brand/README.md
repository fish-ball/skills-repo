# devops-flow 品牌图标库

devops-flow 的全部品牌资产：应用图标、托盘图标、标志、字标、横幅与 Web 图标。
所有文件均按原始尺寸交付，不要重绘、改色或拉伸；按场景选对变体即可。

## 目录

| 目录 | 内容 | 用途 |
|---|---|---|
| `svg/` | 矢量源文件 | 网页、文档、二次导出；优先生效 |
| `web/` | favicon、apple-touch、PWA、mask-icon、`site.webmanifest` | 浏览器 / PWA 直接可用的一套 Web 图标 |
| `png/app/` | 方形应用图标 16–1024 | 桌面应用、启动器、商店图标 |
| `png/app-symbol/` | 应用图标内的符号（无外框）16–1024 | 需要透明背景的场景 |
| `png/app-wordmark/` | 应用图标 + 字标组合 128–1024 | 安装包、关于页、启动画面 |
| `png/symbol/` | 符号变体（渐变 / on-light / ink / white / black，含 `@2x`） | 放在纯色或透明背景上的标志 |
| `png/wordmark/` | 纯字标变体（on-light / on-dark / mono，含 `@2x`） | 只有文字的页眉、页脚、封面 |
| `png/lockup/` | 符号 + 字标横排 / 竖排（on-light / on-dark / mono，含 `@2x`） | 品牌露出、登录页、文档封面 |
| `png/banner/` | 1600×900 横幅与 1200×630 社交分享图 | README 头图、发布页、OG |
| `png/tray/` | 托盘图标 ink / white / template，16–512（含 `@2x`） | 桌面托盘（macOS template 用 template） |
| `ico/` | Windows 应用与托盘 `.ico` | 桌面应用、Windows 快捷方式 |
| `icns/` | macOS 应用 `.icns` | macOS 应用包 |

## 选择规则

- **深色底**用 `on-dark` / 默认渐变；**浅色底**用 `on-light`。
- **单色印刷 / 系统着色**用 `mono` / `ink` / `black` / `white`；macOS 菜单栏模板用 `tray-template`。
- 空间够宽用 `lockup-h`（横排），竖向或方形版面用 `lockup-v` 或 `app-icon`。
- 小尺寸（≤32px）优先 `app-icon-small` / `favicon` / `app-symbol`，不要用细字标。
- 品牌底色 `#070B1A`，强调渐变 `#2DE2E6 → #3B9BFF → #8B5CF6 → #34D399`。

## Web 管理台的使用

`assets/service/static/icons/` 是 `web/` 的部署副本，另加
`app-icon.svg`（来自 `svg/devops-flow-app-icon-small.svg`）：

- `index.html` 通过 `static/icons/` 引用 favicon、apple-touch、mask-icon 与
  `static/icons/site.webmanifest`；页眉、抽屉、手机顶栏使用 `static/icons/app-icon.svg`。
- 服务端为 `/favicon.ico`、`/favicon.svg`、`/apple-touch-icon.png` 提供同源路由，
  便于浏览器默认探测。
- `scripts/deploy_service.sh` 整体同步 `assets/service/static/`，图标随管理台一起部署。
- 更换图标时先更新本目录，再同步 `assets/service/static/icons/`，不要只改其中一边。

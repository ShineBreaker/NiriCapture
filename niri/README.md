# 在官方 Niri 上使用 NiriCapture

本后端面向 Niri 26.04。启动器通过 Niri IPC 读取显示器、活动工作区和选中的窗口，再把捕获图像交给上游 Qt 编辑器。区域和全屏截图使用 grim，单窗口捕获使用 Niri 的 Mutter ScreenCast 服务和 PipeWire。构建产物是独立的 Wayland 客户端。[Niri IPC](https://niri-wm.github.io/niri/IPC.html) · [Niri 屏幕共享](https://niri-wm.github.io/niri/Screencasting.html)

## 构建与安装

准备上游 README 中的 Qt 6、LayerShellQt、OpenCV、音频、FFmpeg 和 OCR 开发依赖。Niri 构建可以省去 Hyprland 开发头文件与 Lua。运行时需要 Python 3、PyGObject、Pillow、GStreamer 的 Gst 和 GstVideo introspection、PipeWire/GL/appsink 插件，以及 grim。滚动截图还需要 slurp。持久剪贴板使用 wl-clipboard；音频使用 PulseAudio 或 PipeWire 的 PulseAudio 服务。窗口捕获需要以桌面会话运行的 Niri、可用的 PipeWire 会话管理器和 GPU。

```sh
cmake -S . -B build-niri -G Ninja \
  -DHYPRCAPTURE_NIRI_ONLY=ON \
  -DHYPRCAPTURE_GAINMAP_HEIC=OFF \
  -DHYPRCAPTURE_USE_SYSTEM_OPENCV=ON \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$HOME/.local"
cmake --build build-niri
cmake --install build-niri
```

确保安装前缀的 `bin` 出现在 Niri 会话的 PATH 中。Guix 可用 `-DHYPRCAPTURE_TRUSTED_BIN_DIRS="$HOME/.guix-home/profile/bin:/run/current-system/profile/bin"` 指定 Qt helper 查找 wl-copy 等工具的目录。截图、缩略图与贴图需要 login1 提供合成器所属登录会话的锁定状态；启动器会验证 Niri IPC 与 Wayland 显示属于同一进程。

## 快捷键

把以下条目合并到 Niri 配置的 `binds`，已有的同名按键需要选择保留哪一项。

```kdl
binds {
    Print { spawn "niricapture" "--mode" "region" "--in-place-edit-toolbar" "1"; }
    Shift+Print { spawn "niricapture" "--quick" "--mode" "fullscreen"; }
    Ctrl+Print { spawn "niricapture" "--mode" "window" "--in-place-edit-toolbar" "1"; }
    Alt+Print { spawn "niricapture" "--record-toggle"; }
    Mod+Print { spawn "niricapture" "--scroll"; }
}
```

- **窗口截图**使用原生选择器。点击目标，Esc 取消。用 `--quick --mode window` 抓取当前焦点窗口。窗口截图和录制都按窗口 ID 取流。
- **滚动长图**使用同一个快捷键开始和结束。第一次按 Mod+Print 后拖出可见区域，在应用里正常滚动。第二次按同一快捷键结束捕获，进入标注编辑器。选区应只包含需要拼接的内容。五分钟后自动结束采集。
- **脚本**可调用阻塞式命令。`niricapture-shot region -o capture.png --timeout 30` 阻塞等待选择。用 `-o -` 输出 PNG，用 `--editor` 标注。成功、取消、错误分别返回 0、1、2。
- **录屏**支持定时停止。`niricapture --quick --record --mode fullscreen --record-max-seconds 10` 录制十秒。`niricapture --record-stop` 提前结束当前 Niri 实例的录制。封装失败时查看 stderr 中的恢复目录。
- **设置**通过命令行传入。`niricapture-ui --help` 列出共用 Qt 参数，例如 `--clipboard 0`、`--record-audio system`、`--watermark` 和 OCR 选项。Niri 快捷键可直接把这些参数传给 `niricapture`。PaddleOCR 的独立命令行探测请显式传 `--url`。

## 兼容情况

| 功能 | 在 Niri 上的行为与验证范围 |
| --- | --- |
| 全屏、区域与阻塞式 PNG | 已在单输出嵌套会话核对全屏背景像素、选区尺寸、正常导出、取消和超时。 |
| 滚动截图 | 可见区域连续采样，使用上游 ScrollStitcher 拼接，并在结束后进入共用编辑器。已在测试应用滚动六次，将 241×251 选区导出为 241×443，新增高度和实际滚动量一致。重叠视口拼接得到与原图逐像素相同的 192×512 长图。即时悬浮预览和捕获中标注暂缺。 |
| 录屏和系统音频 | 已用 ffprobe 验证单输出 H.264、倒计时、定时结束、主动停止、AAC 音轨，并在独立音频服务中测得测试音。单输出优先使用 PipeWire，嵌套会话或跨输出选区可使用 grim；帧率取决于采集和编码速度。 |
| 动画 | 已在测试桌面生成并解码 GIF、APNG 和 WebP。静止内容可能由 WebP 编码器合并为单帧。 |
| 独立窗口 | 依赖 Niri 的 RecordWindow、DMA-BUF 和 GStreamer GL。Niri 26.04 的嵌套后端没有投屏所需的 GBM 设备，已验证其错误路径。完整桌面的像素、透明度、录制和按窗口采音尚待端到端验收。平铺窗口缺少全局坐标时，编辑器在该输出中央展示独立窗口图像。 |
| 标注、贴图、缩略图、剪贴板、水印、OCR、翻译 | 复用上游 Qt 实现。已逐像素比对 Wayland 剪贴板与磁盘上的 PNG，实测了阻塞式导出和滚动图编辑器。各 OCR 引擎、外部 HTTP 服务与所有交互组合仍需分别验证。 |
| 多显示器、混合缩放、旋转、麦克风和回声消除 | 已接入共用选项和音频 helper，尚缺硬件组合的实测。多输出截图逐屏冻结，不保证同一刷新时刻。 |
| HDR、窗口装饰、真实背景 | 当前输出 SDR。没有上游所需的线性 HDR 帧或窗口后方独立场景。取流以 Niri 提供的装饰和遮罩为准，无法单独重绘阴影与边框。 |
| 选择器与合成器集成 | 区域覆盖层的窗口列表、滚轮切换被遮挡窗口、Hymission 与 Hyprland 专用 GSR 录制后端未移植。请使用窗口模式的 Niri 选择器。 |
| 锁屏 | 监听 login1 的 Lock、LockedHint 和连接关闭，终止旧一代捕获会话。Niri 在主桌面会话异步设置 LockedHint。该通知与合成器内部的锁定时刻之间存在时间差，真实锁屏和多座席切换仍待验收。 |

窗口投屏接口、嵌套后端的设备限制和锁屏通知可对照官方实现。[ScreenCast](https://github.com/niri-wm/niri/blob/v26.04/src/dbus/mutter_screen_cast.rs) · [GBM 后端](https://github.com/niri-wm/niri/blob/v26.04/src/backend/mod.rs) · [LockedHint](https://github.com/niri-wm/niri/blob/v26.04/src/niri.rs)

装有 Cage、dbus-run-session 和 ffprobe 时，可运行以下端到端检查。脚本启动私有总线、PipeWire 和嵌套桌面，核对全屏像素、视频尺寸与时长。

```sh
python3 niri/smoke_test.py "$HOME/.local/bin/niricapture"
```

## 跟进 HyprCapture 上游

本仓库的 `origin` 是 NiriCapture，`upstream` 是 HyprCapture。新克隆需设置一次 `git remote add upstream https://github.com/gfhdhytghd/HyprCapture.git`。保存本地修改后，在维护分支合并上游更新。

```sh
git fetch upstream
git log --oneline HEAD..upstream/master
git merge upstream/master
```

项目保留上游 Git 历史和默认 Hyprland 构建。Niri 专属代码集中在 `niri/`、`src/niri/` 和 `cmake/Niri.cmake`。上游改动共用的会话协议、Qt 界面或构建入口时，仍可能需要解决合并冲突。合并后分别构建默认配置和 Niri 配置；在 Niri 构建中用 `-DBUILD_TESTING=ON` 启用测试，然后运行 `ctest --test-dir build-niri --output-on-failure`。

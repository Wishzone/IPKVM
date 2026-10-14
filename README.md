# NanoPC-T6 IPKVM

在 NanoPC-T6 上通过浏览器观看 HDMI IN，并通过 USB OTG 操作连接的电脑。

已为这块板卡部署：Ubuntu 24.04 / RK3588 / Linux 6.1.118。默认网页端口 **8090**。服务使用系统 Python 3.12，与现有 YOLO / RKNN 环境独立。

## 使用

1. 将被控电脑的 HDMI 输出连接到板卡 **HDMI IN**，将板卡 **USB OTG** 用数据线连接到同一台电脑。
2. 同一网络访问 `http://192.168.1.200:8090/`。若板卡地址改变，换成新地址。用户名 `pi`，首次安装随机生成网页密码；网页密码与 SSH 密码独立。
3. 登录后点击「接管控制」，或直接点击「全屏」自动接管。全屏工具条默认隐藏，鼠标移到最顶部时展开，移开后收起。也可按 `Ctrl+Alt+空格` 调出工具条（会退出相对鼠标捕获）；点击画面继续操作。工具条提供控制权、Esc、Tab、组合键、更多按键和退出全屏；Ctrl+Alt+Del、Win、F1–F12 等可用按钮发送。
4. 默认绝对位置鼠标适合桌面操作。多显示器或游戏可切换「相对移动」，点击画面锁定鼠标。启用实体键盘捕获后，短按 Esc 发送给被控电脑，长按 Esc 约 2 秒可退出浏览器捕获。
5. 点击「释放控制」恢复观看。切换窗口、关闭页面、控制连接断开或心跳超过 5 秒，服务器都会释放按键。只允许一个浏览器接管，其他浏览器可以观看。

网页使用 MJPEG。默认视频宽度 1280、目标 30 FPS、JPEG 画质 80，可在侧栏调整；实际帧率由采集、编码及网络决定，网页显示测量值。HDMI 输入刷新率和网页帧率相互独立，支持 240 Hz 输入不意味着网页能输出 240 FPS。多个观看者共享一次编码，但每人占用一份传输带宽。

## 全屏实体键盘与本机入口

浏览器可能占用 Esc、功能键和系统快捷键。网页会正常转发能收到的键盘事件，全屏快捷键按钮可直接发送这些按键。支持 Keyboard Lock 的浏览器在全屏接管后会请求捕获实体键盘；若出现浏览器权限提示，需要允许键盘捕获。未授权或不支持时，按钮仍可使用。系统限制的组合键也可通过按钮发送。

Chrome 的 Keyboard Lock 需要安全上下文，普通 `http://192.168.1.200` 不具备这个条件。项目附带仅监听本机回环地址的入口，供当前 Windows 使用，不需要更改浏览器安全设置，也不保存登录密码：

```powershell
& .\IPKVM\tools\open_local_console.ps1
```

它会在后台运行小型 TCP 转发，并打开 `http://127.0.0.1:8091/`。使用相同的网页账号登录，再进入全屏。电脑重启后重新运行脚本即可。板卡地址变更时，可用 `python tools/local_console.py --host 新地址` 启动。

该入口只转发到局域网板卡，不提供公网隧道。远程访问仍可使用下文 SSH 隧道；浏览器的 `http://127.0.0.1:8090/` 同样是可信本机入口。参考 [Chrome Keyboard Lock 文档](https://developer.chrome.com/docs/capabilities/web-apis/keyboard-lock) 与 [安全上下文说明](https://developer.mozilla.org/en-US/docs/Web/Security/Secure_Contexts)。

本项目支持键鼠和视频；没有电源继电器控制、虚拟光驱或音频。浏览器对某些系统快捷键无法拦截，可以使用页面组合键按钮。中文输入法由被控电脑处理。

## 部署与维护

依赖：`python3-aiohttp python3-numpy python3-opencv libopencv-dev g++ pkg-config v4l-utils`。本板原来已经安装大部分依赖，新部署只补充了 aiohttp 及其小型依赖。

```sh
cd /home/pi/IPKVM
sh build.sh
python3 -m unittest discover -v
sudo sh deploy/install.sh
```

前端事件回归测试在安装了 Node.js 的电脑上运行：`node --test IPKVM/tests/frontend.test.js`。测试全屏自动接管、Esc 转发、工具条点击、焦点变化、键盘捕获取消及断线释放，不连接 USB。

安装会复用已有的 `g1` USB gadget，保留 `hid.0` 键盘和 `hid.1` 相对鼠标，新增 `hid.2` 绝对鼠标。首次添加接口会短暂重新枚举 USB，后续启动检查是幂等的。首次 USB 配置备份位于 `/var/lib/nanopc-ipkvm/original-gadget/config.json`。

HDMI EDID 来自这块板卡现有的已校验配置，开机校验并按需恢复。原始 EDID 如需更改时会备份到 `/var/lib/nanopc-ipkvm/original.edid`。不会自动改变被控电脑选择的刷新率。

服务主进程以独立 `ipkvm` 用户运行，只有 `video` 组和 HID 设备权限。创建 USB gadget 的特权操作由独立 root 服务完成。

```sh
sudo systemctl status nanopc-ipkvm.service nanopc-ipkvm-gadget.service
sudo journalctl -u nanopc-ipkvm.service -n 60 --no-pager
sudo systemctl restart nanopc-ipkvm.service
sudo systemctl stop nanopc-ipkvm.service
sudo python3 /home/pi/IPKVM/deploy/password.py
sudo systemctl restart nanopc-ipkvm.service
```

采集硬件测试（会短暂中断网页视频；需先停止 YOLO）：

```sh
sudo systemctl stop nanopc-ipkvm.service
python3 tools/check_capture.py
sudo systemctl start nanopc-ipkvm.service
```

配置文件 `/etc/nanopc-ipkvm/config.json` 保存用户名、加盐 PBKDF2 密码摘要、监听地址和端口；不保存明文密码。修改后重启服务生效。登录有效期为 12 小时，重启服务使旧登录失效。

需要从外网访问时，可以利用现有 SSH 通道：

```powershell
ssh -i C:\Users\wishzone\.ssh\NanoPC-T6 -p 10122 -L 8090:127.0.0.1:8090 pi@www.wishzone.top
```

然后访问 `http://127.0.0.1:8090/`。当前没有为 KVM 新增公网端口转发；明文 HTTP 适用于可信局域网，外网通过 SSH 隧道加密。

## 与 YOLO 切换

HDMI 采集设备不能同时被两个程序占用。使用原 YOLO 前先执行 `sudo systemctl stop nanopc-ipkvm.service`，结束 YOLO 后再启动 IPKVM。不要同时运行 YOLO 的 USB 重建脚本和 IPKVM 控制服务。已有 YOLO 源码和模型没有被修改。

## 停用 / 恢复 USB

```sh
sudo systemctl disable --now nanopc-ipkvm.service nanopc-ipkvm-gadget.service
```

停用后键盘鼠标接口仍保留，进程会发送释放报告。若要只恢复原键盘与相对鼠标，可以在服务停止后运行以下命令（会短暂断开 USB）：

```sh
sudo sh -c '
g=/sys/kernel/config/usb_gadget/g1
echo "" > "$g/UDC"
rm "$g/configs/c.1/hid.2"
rmdir "$g/functions/hid.2"
printf fc000000.usb > "$g/UDC"
'
```

## 结构与验证

- `native/capture.cpp`：V4L2 multi-planar mmap 采集、RGA 硬件缩放（CPU 回退）、DMA fence 等待与释放、完整资源清理及丢弃旧帧。
- `ipkvm/video.py`：采集重连、JPEG 编码和共享最新帧。
- `ipkvm/hid.py`：HID 报告、互斥控制权、按键释放、断线恢复。
- `ipkvm/server.py`：登录、MJPEG、截图、状态和同源 WebSocket 控制。
- `web/`：无需 CDN 的网页控制台。
- `deploy/`：开机服务、USB / EDID 初始化、安装和密码管理。
- `tests/`：HID 打包、输入校验、控制权竞争、断线释放、登录和 WebSocket 来源校验。控制测试使用模拟 HID，不向被控电脑输入文字。

板卡的低延迟 HDMI 驱动通过 `timecode.userbits` 传出 fence 文件描述符；采集必须等待并关闭它，重连时还需清理没有出队的 HDMI fence。本项目按 [FriendlyElec 内核驱动](https://github.com/friendlyarm/kernel-rockchip/blob/nanopi6-v6.1.y/drivers/media/platform/rockchip/hdmirx/rk_hdmirx.c) 的接口处理，避免长期运行耗尽文件句柄。

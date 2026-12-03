# CFRP 红外测温与串口记录

在工程根目录运行：

```powershell
python CV/cam_run/run_fotric.py
```

如缺少依赖，可执行 `python -m pip install PyQt5 opencv-python numpy matplotlib`。当前上位机使用 PyQt5 自带的 QSerialPort，无需 pyserial。

已在 `yolo5` 的 Python 3.8 环境验证，也可以直接指定该环境的解释器：

```powershell
& D:/anaconda3/envs/yolo5/python.exe CV/cam_run/run_fotric.py
```

## 接线与使用

- CH340 TX → STM32 PA15，CH340 RX ← STM32 PB3，两边 GND 连接。使用与板子匹配的 3.3 V TTL 逻辑。USART2 为 115200、8N1；原 HMI 继续走 USART1。
- 只有一只 CH340 时程序会自动连接；也可在左上选择端口并连接。此台电脑已在 COM7 验证。
- HMI 分段控温页修改后点“应用参数”。电脑收到完整的温度和保温时长后显示设定阶梯线，四个读数在曲线下方。
- HMI 的启动请求通过主控检查后，电脑自动创建记录文件。温度帧到达后按约 5 次/秒记录，缺测写空值。HMI 停止、板端故障或关闭上位机时写入结束标记并关闭文件。记录目录用“打开加热记录”查看。
- 设定线是 HMI 已应用的温度方案。当前加热固件仍为 150 W 功率闭环，设定线用于比较实验数据。

## 图像和温度来源

“连接 RTSP”输入设备实际的完整视频地址，也可以用 `--rtsp` 参数。普通视频负责等比例显示热像。对接采集程序时，可用 `--radiometric-dir` 指定逐像素温度的输出目录。支持 `.npy` 二维数字数组或纯数值 `.csv`。建议先写临时文件，再原子更名为 `latest.npy`，持续覆盖它。程序从同一矩阵生成热像和区域温度，不需要在画面中框选。采用论文中的分割流程，默认机位是管件横向居中。

实测源应提供已经转换为摄氏度且与像素对齐的辐射矩阵。普通 RTSP 画面不会被换算成实测温度。厂商确认 628C 具备独立全辐射流；厂家 SDK 的直接调用留待取得型号对应的包和接口文档后接入。可参考 [FOTRIC 600C 产品页](https://www.fotric.cn/products/38) 和 [FOTRIC 技术支持](https://www.fotric.com/support)。

单图使用“导入单图”选图片、CSV 或 NPY，左侧立即显示原图，再点“处理并保存”。带同名 CSV 的图片自动使用配对矩阵。工程内三张 `CV/fotric_*.png` 使用已知色标，结果标为估算。每张图保存 9 张独立论文子图和 `温度结果.txt`，过程图不会弹出。区域温度显示在同一组温度卡片，点击“返回实时”切回相机画面和实时读数。单图结果不进入加热曲线或发往主控。

默认保存目录：

- `CV/cam_run/data/heating/`，每次加热独立的 UTF-8 TXT。
- `CV/cam_run/data/images/`，每次单图处理独立的结果子目录。

`--data-dir` 可指定另一根目录。

## USART2 协议

帧为 `$内容*四位大写十六进制CRC\n`，CRC-16/CCITT-FALSE，初值 `0xFFFF`。CRC 对 `$` 和 `*` 之间的 ASCII 内容计算。

| 方向 | 内容 | 用途 |
|---|---|---|
| 主控 → PC | `S,run_id,recording,start_ms,now_ms,fault_hex,plan_revision` | HMI 已接受启动或停机状态，约 200 ms 心跳 |
| 主控 → PC | `P,plan_revision,index,count,target_c,hold_s` | 已应用温段，索引从 0 开始，周期重发整套方案 |
| PC → 主控 | `T,mean100,high100,low100` | 实时辐射矩阵的区域平均、最高、最低，单位 0.01 ℃ |

主控拒绝坏 CRC，超过 2 秒无有效数据后温度无效。该端口只接收测温值，启停仍由 HMI 控制。软件联测 `python Tests/test_vision_pc.py`，固件回归 `./Tests/run.ps1`。

"""OCR 调参（live 运行时与离线工具共用，避免两边漂移）。

`det_limit_side_len`：onnxocr 检测前会把整帧长边缩到这个值。
- 默认 960：1463 宽的游戏窗口会缩到 960，小字（科目名/按钮）常掉；
- 1280：2026-12-07 离线 72 帧实测名字命中 96.7%；
- 1536：命中 98.9%，OCR 实测 0.158s/帧（960 是 0.126s，只慢 25%）。
  2026-12-08 同一张科目页实拍对比：960 读「決定/赢得比赛」，1280 读
  「決定/贏得比赛」，**1536 读「决定/赢得比赛」** —— 选 1536。

live 侧 ok-script 的 onnxocr 初始化只传 use_npu/use_openvino，不会读
`src/config.py` 的 `ocr.params`；`src/config.py` 在导入时给
`ONNXPaddleOcr.__init__` 补这个默认值（见那里的说明）。
"""

DET_LIMIT_SIDE_LEN = 1536

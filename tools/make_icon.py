"""从 P5 的 512 图标生成 Windows ICO（多尺寸）"""
from PIL import Image

src = Image.open("assets/icons/icon-512.png").convert("RGBA")
sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
src.save("build/icon.ico", sizes=sizes)
print("icon ok")
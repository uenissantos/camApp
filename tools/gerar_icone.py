"""Gera icone.ico/icone.png (camera) sem depender de arquivo binario no repo."""
from PIL import Image, ImageDraw

S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([8, 8, S - 8, S - 8], radius=48, fill=(23, 32, 48, 255))
d.rounded_rectangle([38, 86, 168, 182], radius=18, fill=(240, 244, 248, 255))
d.polygon([(168, 108), (226, 82), (226, 186), (168, 160)], fill=(56, 189, 248, 255))
d.ellipse([72, 104, 134, 166], fill=(23, 32, 48, 255))
d.ellipse([88, 120, 118, 150], fill=(56, 189, 248, 255))
d.ellipse([98, 128, 110, 140], fill=(255, 255, 255, 255))
d.rectangle([92, 182, 114, 214], fill=(240, 244, 248, 255))
d.rounded_rectangle([62, 212, 144, 228], radius=8, fill=(240, 244, 248, 255))
img.save("icone.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                             (64, 64), (128, 128), (256, 256)])
img.save("icone.png")
print("icone.ico gerado")

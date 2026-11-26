# -*- coding: utf-8 -*-
"""从 v2 设备模型导出 GLB（供网页三维场景加载）
用法：blender -b --python tools/export_glb.py
输出：assets/greenhouse.glb
"""
import bpy
import os

PROJ = r"F:\草莓大棚\智能系统-演示"
SRC = r"F:\草莓大棚\温室模型\草莓大棚-智慧温室-v2.blend"
OUT = os.path.join(PROJ, "assets", "greenhouse.glb")

bpy.ops.wm.open_mainfile(filepath=SRC)

# 移除相机与灯光（三维场景里由 three.js 提供）
c = bpy.data.collections.get("08-相机灯光")
if c:
    for ob in list(c.objects):
        bpy.data.objects.remove(ob, do_unlink=True)

# 外遮阳网会挡住俯视视线，导出时先移除以保持场景通透
c = bpy.data.collections.get("05-外遮阳")
if c:
    for ob in list(c.objects):
        if "网" in ob.name:
            bpy.data.objects.remove(ob, do_unlink=True)

os.makedirs(os.path.dirname(OUT), exist_ok=True)
bpy.ops.export_scene.gltf(
    filepath=OUT,
    export_format='GLB',
    export_apply=True,
    export_yup=True,
    export_cameras=False,
    export_lights=False,
)
print("EXPORTED", OUT, os.path.getsize(OUT))
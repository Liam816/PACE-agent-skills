# 自研 Embree 渲染后端

六种方案都可从导出的静态产品 GLB 出图。默认不启用。根据用户目标选择，适合不透明部件、装配和轮廓检查、CPU 多机位预览。只需已有模型出图时直接用副本。保留原方案短名，单独记录后端。只要几何或免渲染时无需安装、探测或编译。

[Python 入口](../scripts/embree_render.py) 读取 GLB、相机与材质。[C++ 源码](../scripts/embree_trace.cpp) 源自 `dual_arm/trace.cpp`，用 Embree 3 做求交和遮挡，采用固定棚灯、近似高光、软阴影和环境遮蔽。已去掉原机器人的底盘阴影和固定地面。材质和布光适合预览。要求真实折射、透射、清漆、复杂反射、指定 HDRI 或原生 Blender 节点时，优先保留相应的完整渲染环境。

## 输入和运行

使用[选帧与标定](input.md)中的 `PY` 和 `SKILL`。需要 NumPy、Pillow、trimesh、C++17 编译器、匹配的 Embree **3** 头文件与动态库。使用已有开发环境时可由系统链接，或设置 `EMBREE_ROOT` 指向含 `include/embree3/rtcore.h` 且在根目录、`lib` 或 `lib64` 下提供动态库的目录。也可传 `--embree-root`。本机测试使用 macOS 上 Marvin 工程已有的 Mitsuba 依赖。脚本临时编译，技能包不附第三方二进制。

~~~sh
# 当前目录为 Robotics-Sim 时可用这份已有的 Embree 3
export EMBREE_ROOT="$PWD/dual_arm/work/vendor/mitsuba"
"$PY" -B "$SKILL/scripts/embree_render.py" "$MODEL" --out "$JOB/studio.png" --size 960 720
"$PY" -B "$SKILL/scripts/embree_render.py" "$MODEL" --camera "$JOB/camera.json" \
    --transparent --samples 4 --rays 4 --out "$JOB/match.png"
~~~

`MODEL` 为含内嵌资源的 GLB，`JOB` 为本次作业目录。使用新 PNG 路径。未传相机时自动取景，标准输出 JSON 包含实际相机、三角数、模式和简化项。将其中的 `camera` 对象单独保存即可复用。多方案比较先对齐模型，固定一套相机，禁止分别自动取景后评分。

- 支持活动场景下的静态三角网格、节点变换、多图元及材质。用未压缩的稠密访问器，先把实例展开，动画或骨骼固定到目标姿态。USDZ 需先导出并检查 GLB 副本。
- 常规模式读取线性基色系数、金属度、粗糙度、发光系数及 UV0 上的基色、金属粗糙度、法线和遮蔽图。贴图双线性采样，法线用逐三角形切线近似，两面着色。历史 Marvin GLB 的系数写成了 sRGB，复现其外观时追加 `--srgb-factors`。标准 glTF 保持默认。
- 遇到透明、材质扩展等无法还原的特性时，常规模式报错。仅检查几何可用 `--clay` 输出不透明中性白模。允许近似外观时可用 `--approximate`，记录被省略的特性，标注“不透明简化预览”。两种模式都不改原资产。`--transparent` 只让背景透明。
- 依赖不满足或模型不兼容时，若后端由 agent 自选，可选已有兼容后端并报告实际选择。用户指定 Embree 时说明具体障碍，保留模型并继续能完成的检查，未经同意不替换指定输出。

## 同机位与批量出图

相机文件使用 GLB 世界坐标和 OpenCV 约定，`X_camera = R X_glb + t`，单位与 GLB 一致。右、下、前为相机正轴。示例相机从 +Z 朝原点看。

~~~json
{"width":960,"height":720,"K":[[1050,0,480],[0,1050,360],[0,0,1]],"R":[[1,0,0],[0,-1,0],[0,0,-1]],"t":[0,0,2],"k1":0}
~~~

`K` 与输出宽高和裁切一致。无畸变时省略 `k1`，轻微单径向畸变可用 `k1`，其余先去畸变。核对正深度和原帧轮廓。若从 Marvin 的 `poses.npz` 迁移，令 `[R0 | t0] = m[i]`，`A = [[1,0,0],[0,0,-1],[0,1,0]]`，则 `R = R0 @ A`，`t = (t0 - 365 * R0[:,2]) / 1000`。此变换只适用于该工程的地面和轴向。

提取轮廓时可用 `--clay --transparent`，从 PNG 的 Alpha 读取前景覆盖率。用同一参数比较各方案时，透明件也按实体外形计算。

多帧时把技能的 `scripts/` 加入 Python 搜索路径，复用一次编译和建场。仅在用户要求成片时接入[展示视频](showcase.md)。

~~~python
from embree_render import Renderer

with Renderer(model_path) as renderer:
    for camera, output in shots:
        rgba = renderer.draw(camera, samples=4, rays=4, transparent=True)
        with open(output, "xb") as stream:
            rgba.save(stream, format="PNG")
~~~

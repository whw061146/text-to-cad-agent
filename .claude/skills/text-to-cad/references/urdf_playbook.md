# URDF 结构范式（从工业级真实模型蒸馏）

依据：Drake iiwa14（BSD-3）、Kinova Gen3 Lite（BSD-3）、Robotiq 2F-85（BSD-3）、
Unitree Go2（BSD-3）的官方 URDF。本地素材在 `assets/ros2_kortex/`。

前端用 urdf-loader 加载并驱动关节，所以结构正确性直接决定演示效果。

## 四条最容易写错的规则

### 1. 三个 origin 是三个独立的量

```xml
<link name="link_1">
  <inertial>
    <origin xyz="0 -0.03 0.12"/>   <!-- 质心位置 -->
    <mass value="5.76"/>
    <inertia ixx="0.033" ixy="0" ixz="0" iyy="0.0333" iyz="0" izz="0.0123"/>
  </inertial>
  <visual>
    <origin xyz="0 0 0"/>          <!-- mesh 自身坐标系对齐 link 原点 -->
    <geometry><mesh filename="link_1.stl"/></geometry>
  </visual>
  <collision>
    <origin xyz="0 -0.014 0.14"/>  <!-- 原语包围体要自己偏移去套住实际几何 -->
    <geometry><cylinder length="0.29" radius="0.101"/></geometry>
  </collision>
</link>
```

`inertial/origin` 是**质心**，`visual/origin` 是 mesh 摆放，`collision/origin` 是
包围体摆放。三者几乎总是不同。生成时最常见的错误是三个都写 `0 0 0`。

### 2. 姿态编码进 joint origin 的 rpy，axis 保持 `0 0 1`

```xml
<joint name="joint_2" type="revolute">
  <parent link="link_1"/>
  <child link="link_2"/>
  <origin rpy="1.570796326794897 0 3.141592653589793" xyz="0 0 0.2025"/>
  <axis xyz="0 0 1"/>
  <limit effort="320" lower="-2.0944" upper="2.0944" velocity="1.4835"/>
  <dynamics damping="0.5"/>
</joint>
```

工业臂靠 joint `<origin rpy>` 里的 ±π/2 翻转实现「肩-肘-腕」交替正交，
`<axis>` 恒为 `0 0 1`。**不要每个关节都去改 axis** —— 那样很难保证轴系一致，
也是「关节转起来方向不对」的主因。rpy 用弧度且写足精度。

### 3. inertia 非对角项不为零

真实 CAD 算出来的惯量张量，非对角项 `ixy/ixz/iyz` 在 `1e-7 ~ 1e-4` 量级，
比对角项小 2~4 个数量级但**不是 0**。全零非对角项 + 三个对角项完全相同
（如 `ixx=iyy=izz=0.001`）是「假 URDF」的典型标志。

量级基准（1kg 级、0.1m 尺度的铝制臂节）：

```xml
<inertia ixx="0.00335854" ixy="3.9E-07"  ixz="0.00010989"
         iyy="0.003311"   iyz="1.91E-06" izz="0.00077158"/>
```

对角项 `1e-3 ~ 1e-2`，非对角项 `1e-7 ~ 1e-4`。

### 4. 平行夹爪只有一个驱动关节，其余全 mimic

```xml
<joint name="left_knuckle_joint" type="revolute">
  <axis xyz="0 -1 0"/>
  <origin xyz="0.0306 0 0.0549"/>
  <limit effort="50" lower="0.0" upper="0.8" velocity="0.5"/>
</joint>
<joint name="right_knuckle_joint" type="revolute">
  <axis xyz="0 -1 0"/>
  <origin xyz="-0.0306 0 0.0549"/>
  <limit effort="50" lower="-0.8" upper="0.0" velocity="0.5"/>
  <mimic joint="left_knuckle_joint" multiplier="-1"/>
</joint>
```

urdf-loader **原生支持 mimic**，所以写对之后网页上拖一个滑块整个夹爪协同开合，
演示效果很好。开合行程写 `lower="0.0" upper="0.8"` rad。

## 命名与拓扑约定

```
world --fixed--> base_link --joint_1--> shoulder_link --joint_2--> arm_link
  --joint_3--> forearm_link --joint_4--> lower_wrist_link
  --joint_5--> upper_wrist_link --joint_6--> end_effector_link
  --fixed--> tool_frame
```

- 根部用 `world --fixed--> base_link`，让机器人能被摆放
- link 用语义名（shoulder/arm/forearm/wrist），joint 用 `joint_1..joint_N`
- 末端必须有一个 `type="fixed"` 的 `tool_frame`（TCP）
- 四足用 `FL_/FR_/RL_/RR_` 前缀

## joint limit 典型值

| 场景 | lower/upper | effort | velocity |
|---|---|---|---|
| 6 轴协作臂关节 | ±2.6 rad（±150°） | 10（小臂）~320（大臂）N·m | 1.6 rad/s |
| 夹爪 | 0 ~ 0.8 rad | 50 | 0.5 |
| 四足大腿 | -1.57 ~ 3.49 | 23.7 | 30.1 |

## visual 用 mesh，collision 用原语

这是工业 URDF 的主流做法，也是本项目该产出的形态：visual 引用生成的
`link_*.stl`，collision 用 `<box>` / `<cylinder>` / `<sphere>` 近似。
好处是碰撞检测快得多，且避开 mesh 自交带来的数值问题。

```xml
<collision>
  <origin rpy="0 1.5707963267948966 0" xyz="0 0 -0.1065"/>
  <geometry><box size="0.213 0.0245 0.034"/></geometry>
</collision>
```

注意 collision 原语通常需要 `rpy` 把长轴转到 link 方向。

## 单位

STL 是毫米，URDF 是米。每个 `<mesh>` 必须写 `scale="0.001 0.001 0.001"`，
joint `<origin>` 的 xyz 用米（80mm → 0.08）。

## 可参考的本地素材

| 文件 | 用途 |
|---|---|
| `assets/ros2_kortex/kortex_description/robots/gen3_lite.urdf` | 6 轴臂完整范例，纯 URDF 无需 xacro |
| `assets/ros2_kortex/kortex_description/robots/gen3_2f85.urdf` | 臂 + Robotiq 夹爪，含 mimic 联动 |

License：BSD-3（Kinova inc. / PickNik Robotics），可商用。

**License 红线**：Universal Robots 的 `ur15/ur18/ur20/ur30/ur8long` mesh 带
独立的专有条款（仅限非商用），经典 6 款 ur3/3e/5/5e/10/10e/16e 才是 BSD-3。
Hello Robot Stretch 是 CC-BY-NC-SA，iCub 是 CC-BY-SA，都不能商用。

// ============ 反向代理子路径适配 ============
// 挂在 https://host/some/prefix/ 这类子路径下时 BASE 即该前缀; 本地直连 BASE='' 行为不变。
// 规范: 代码里一律写绝对路径(/api/...), 出站前统一包 api(); 静态标签(<link>/<script>/importmap)
// 由 index.html 头部的运行时 <base> 脚本负责, 两者互不干扰(api() 产出的带前缀绝对路径不受 <base> 影响)。
const BASE = location.pathname.replace(/\/+$/, '');
const api = (p) => BASE + p;

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import URDFLoader from './vendor/urdf/URDFLoader.js';

// ============ Three.js 场景 ============
const stage = document.getElementById('stage');
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x07111F);

const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 5000);
camera.position.set(160, -160, 140);
camera.up.set(0, 0, 1); // CAD 习惯: Z 向上

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(window.devicePixelRatio);
renderer.toneMapping = THREE.ACESFilmicToneMapping;   // 电影级色调映射, 高光不过曝
renderer.toneMappingExposure = 1.15;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
stage.appendChild(renderer.domElement);

// 影棚环境光照(IBL): 金属/清漆材质的反射来自它, 是"质感"的主要来源
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;

scene.add(new THREE.HemisphereLight(0x9DEBFF, 0x150D2E, 0.7));
const dirLight = new THREE.DirectionalLight(0xffffff, 1.1);
dirLight.position.set(150, -200, 300);
dirLight.castShadow = true;
dirLight.shadow.mapSize.set(2048, 2048);
dirLight.shadow.camera.left = -300;
dirLight.shadow.camera.right = 300;
dirLight.shadow.camera.top = 300;
dirLight.shadow.camera.bottom = -300;
dirLight.shadow.camera.far = 1200;
dirLight.shadow.bias = -0.0004;
scene.add(dirLight);

const grid = new THREE.GridHelper(500, 25, 0x35E6FF, 0x16304A);
grid.rotation.x = Math.PI / 2; // 放到 XY 平面 (Z-up)
scene.add(grid);

// 接地软阴影平面
const shadowPlane = new THREE.Mesh(
  new THREE.PlaneGeometry(1200, 1200),
  new THREE.ShadowMaterial({ opacity: 0.16 }),
);
shadowPlane.position.z = -0.1;
shadowPlane.receiveShadow = true;
scene.add(shadowPlane);

let modelGroup = new THREE.Group();
scene.add(modelGroup);
window.__t2cModelGroup = modelGroup;   // 供自动化测试确认模型真的进了场景

// 机器人(URDF)关节动画状态 —— 必须在渲染循环启动前声明
let currentRobot = null;
let robotJoints = [];
let robotAnimating = false;
let robotClock = 0;

// 任务演示(夹取)状态 —— 同理: animate() 首帧在模块初始化期同步跑, 引用的 let
// 必须先声明, 否则 TDZ 直接抛。定义逻辑在下方 loadTaskDemo 那一段。
let taskMotion = null;
let taskEgg = null;
let taskProgress = 0;
let taskPlaying = false;
let taskAttached = false;
let taskAttachLink = null;
let taskEggRest = null;
let taskEggLocal = null;   // 蛋相对夹爪的固定局部坐标(抓取姿态下算), 挂接后用它

// 装配回放状态 —— 和上面同理必须提前声明。clearModel() 在模块初始化期就会被
// 调用到, 而 let 声明有暂时性死区: 声明写在 clearModel 之后会直接抛
// "Cannot access 'asmPlaying' before initialization", 整个模块加载失败。
let asmParts = [];          // {id, mesh, offset:Vector3, desc, volume, bad, index}
let asmDoc = null;
let asmProgress = 1;        // 0=全散开, 1=装配完成
let asmPlaying = false;

// 零件直播状态 —— 同理必须在 animate() IIFE 之前声明: 第一帧是模块初始化期
// 同步跑的, animateLiveFade 引用未初始化的 let/const 会直接 TDZ 崩掉整个模块。
let streamedIds = new Set();  // 已流式加载的零件 id
let liveText = '';            // 追加到主浮层文案末尾的直播状态
const liveFading = [];        // 渐入中的 mesh, animate 循环里推进透明度

function resize() {
  const { clientWidth: w, clientHeight: h } = stage;
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  renderer.setSize(w, h);
}
window.addEventListener('resize', resize);
// 舞台高度还会被这些操作改变: 开关/拖拽流程图抽屉、最大化、拖动左右分栏。
// 它们都不触发 window resize, 只监听 window 的话画布会被拉变形。
if (window.ResizeObserver) new ResizeObserver(resize).observe(stage);
resize();

const frameClock = new THREE.Clock();
(function animate() {
  requestAnimationFrame(animate);
  const dt = frameClock.getDelta();
  animateRobot(dt);
  animateAssembly(dt);
  animateTask(dt);
  animateLiveFade(dt);
  controls.update();
  renderer.render(scene, camera);
})();

// 莫兰迪部件配色(机器人各 link 轮换取色, 单体模型用第一个)
const PART_COLORS = [0x38E8FF, 0xA96CFF, 0xFF4FA3, 0x4DFFB8, 0xFFB84D, 0x6F8CFF, 0xF4F7FF];
// 本轮方案的配色(来自图片解析)。single 给单体 STL/GLB 用;
// 装配件颜色直接读 assembly.json 每件的 color, 不走这里。
let planColors = { single: null };
function makePartMaterial(i = 0, hexColor = null) {
  const valid = typeof hexColor === 'string' && /^#[0-9A-Fa-f]{6}$/.test(hexColor);
  return new THREE.MeshPhysicalMaterial({
    color: valid ? new THREE.Color(hexColor) : PART_COLORS[i % PART_COLORS.length],
    metalness: 0.25, roughness: 0.42, clearcoat: 0.5, clearcoatRoughness: 0.35,
  });
}


function fitCameraTo(object, margin = 1) {
  const box = new THREE.Box3().setFromObject(object);
  const size = box.getSize(new THREE.Vector3());
  const center = box.getCenter(new THREE.Vector3());
  const radius = Math.max(size.x, size.y, size.z, 1) * margin;
  controls.target.copy(center);
  camera.position.copy(center.clone().add(new THREE.Vector3(radius * 1.6, -radius * 1.6, radius * 1.2)));
  camera.near = radius / 100;
  camera.far = radius * 100;
  camera.updateProjectionMatrix();
}

function clearModel() {
  scene.remove(modelGroup);
  modelGroup = new THREE.Group();
  scene.add(modelGroup);
  window.__t2cModelGroup = modelGroup;
  currentRobot = null;
  robotJoints = [];
  robotAnimating = false;
  document.getElementById('btn-animate').classList.add('hidden');
  // 装配状态也要清: 不清的话切到下一个模型时旧零件还在动画循环里被移动,
  // 而它们的 mesh 已经跟着 modelGroup 被移出场景了。
  asmParts = [];
  asmDoc = null;
  asmPlaying = false;
  document.getElementById('btn-assembly')?.classList.add('hidden');
  document.getElementById('assembly-panel')?.classList.add('hidden');
  // 任务演示状态同理要清, 否则旧 motion 会在动画循环里继续驱动新场景
  taskMotion = null;
  taskEgg = null;
  taskPlaying = false;
  taskAttached = false;
  taskAttachLink = null;
  taskEggRest = null;
}

function decorateMeshes(root) {
  let i = 0;
  root.traverse((o) => {
    if (o.isMesh) {
      o.castShadow = true;
      o.material = makePartMaterial(i);
      i += 1;
    }
  });
}

function loadModel(url) {
  clearModel();
  if (url.endsWith('.stl')) {
    new STLLoader().load(url, (geometry) => {
      geometry.computeVertexNormals();
      const mesh = new THREE.Mesh(geometry, makePartMaterial(0, planColors.single));
      mesh.castShadow = true;
      modelGroup.add(mesh);
      fitCameraTo(modelGroup);
    });
  } else if (url.endsWith('.glb')) {
    new GLTFLoader().load(url, (gltf) => {
      if (planColors.single) {
        // 有配色的 GLB 自带 PBR 材质, 别再覆掉, 只补阴影设置
        gltf.scene.traverse((o) => { if (o.isMesh) o.castShadow = true; });
      } else {
        decorateMeshes(gltf.scene);
      }
      modelGroup.add(gltf.scene);
      fitCameraTo(modelGroup);
    });
  } else if (url.endsWith('.urdf')) {
    loadURDF(url);
  }
}

function loadURDF(url, onReady) {
  const loader = new URDFLoader();
  loader.workingPath = url.slice(0, url.lastIndexOf('/') + 1);
  // 回调签名是 (path, manager, material, onComplete) 四参 —— 少接一个就会把
  // material 当成 onComplete 调用, 报 "onComplete is not a function",
  // 表现为关节树正常、模型却一个网格都没有(空机械臂)。
  // 网格是异步加载的, URDF 解析回调触发时它们还没到位 —— 那时取景等于对着
  // 一个空包围盒拍, 模型加载完就落在画面外。计数归零时重新取景。
  let pendingMeshes = 0;
  let urdfRoot = null;
  const meshDone = () => {
    pendingMeshes -= 1;
    if (pendingMeshes === 0 && urdfRoot) {
      fitCameraTo(modelGroup);
      if (onReady) onReady(urdfRoot);    // 网格到齐后再交给任务演示接管
    }
  };
  loader.loadMeshCb = (path, manager, material, onComplete) => {
    pendingMeshes += 1;
    new STLLoader(manager).load(path,
      (geo) => {
        geo.computeVertexNormals();
        onComplete(new THREE.Mesh(geo, makePartMaterial(0)));
        meshDone();
      },
      null, (err) => { onComplete(null, err); meshDone(); });
  };
  loader.load(url, (robot) => {
    robot.scale.setScalar(1000);       // URDF 单位是米, 场景单位是毫米
    robot.rotation.set(0, 0, 0);       // URDF 本就 Z-up, 与场景一致
    // 每个 link 一种莫兰迪色
    let li = 0;
    Object.values(robot.links ?? {}).forEach((link) => {
      const mat = makePartMaterial(li);
      link.traverse((o) => { if (o.isMesh) { o.material = mat; o.castShadow = true; } });
      li += 1;
    });
    modelGroup.add(robot);
    urdfRoot = robot;
    fitCameraTo(modelGroup);       // 先粗取景, 网格到齐后 meshDone() 会再取一次
    if (pendingMeshes === 0) fitCameraTo(modelGroup);
    currentRobot = robot;
    robotJoints = Object.values(robot.joints ?? {})
      .filter((j) => j.jointType && j.jointType !== 'fixed');
    if (robotJoints.length && !onReady) {
      // 普通可动件: 加载完即自由摆动。任务演示模式(onReady)不走这条,
      // 由 loadTaskDemo 接管成编排好的夹取动作。
      const btn = document.getElementById('btn-animate');
      btn.classList.remove('hidden');
      robotAnimating = true;
      btn.classList.add('active');
    }
    if (pendingMeshes === 0 && onReady) onReady(robot);   // 无 mesh 兜底
  });
}

// ============ 任务演示: 机械臂夹取物体(关键帧编排 + 目标物挂接) ============
// 状态变量已在渲染循环之前声明(TDZ), 这里只放逻辑。
function makeEgg(target) {
  const r = target.radius_mm || 22;
  const long = target.long_mm || r * 1.35;
  const geo = new THREE.SphereGeometry(r, 32, 24);
  geo.scale(1, long / r, 1);            // 沿一轴拉长成蛋形
  const mat = new THREE.MeshPhysicalMaterial({
    color: 0xF3E9D2, roughness: 0.5, clearcoat: 0.3,
  });
  const egg = new THREE.Mesh(geo, mat);
  egg.castShadow = true;
  return egg;
}

// 把关键帧在进度 t 处插值成一组关节角, 逐个 setJointValue
function applyTaskPose(t) {
  if (!taskMotion || !currentRobot) return;
  const ks = taskMotion.keyframes;
  let a = ks[0], b = ks[ks.length - 1];
  for (let i = 0; i < ks.length - 1; i += 1) {
    if (t >= ks[i].t && t <= ks[i + 1].t) { a = ks[i]; b = ks[i + 1]; break; }
  }
  const span = b.t - a.t || 1;
  const localT = Math.min(1, Math.max(0, (t - a.t) / span));
  const names = new Set([...Object.keys(a.joints), ...Object.keys(b.joints)]);
  names.forEach((name) => {
    const j = currentRobot.joints[name];
    if (!j) return;
    const va = a.joints[name] ?? b.joints[name];
    const vb = b.joints[name] ?? a.joints[name];
    j.setJointValue(va + (vb - va) * localT);
  });
}

function taskAttachFrameT() {
  const k = (taskMotion.keyframes || []).find((f) => f.attach);
  return k ? k.t : 0.65;
}

// 蛋随进度挂/解: 越过 attach 帧 → 蛋成为夹爪子节点跟着动; 倒放回去 → 放回原位
// 挂接用"抓取姿态下算好的固定局部偏移"(taskEggLocal), 不用 attach()保留世界坐标——
// 跳帧时手臂已到别处, attach()会把蛋钉在半空/地面, 不跟夹爪走。
function updateEggAttach(t) {
  if (!taskEgg || !taskAttachLink) return;
  const at = taskAttachFrameT();
  if (t >= at && !taskAttached) {
    taskAttachLink.add(taskEgg);
    if (taskEggLocal) taskEgg.position.copy(taskEggLocal);
    taskAttached = true;
  } else if (t < at && taskAttached) {
    modelGroup.add(taskEgg);
    if (taskEggRest) taskEgg.position.copy(taskEggRest);
    taskAttached = false;
  }
}

function applyTaskProgress(t) {
  taskProgress = Math.min(1, Math.max(0, t));
  applyTaskPose(taskProgress);
  updateEggAttach(taskProgress);
}

function loadTaskDemo(urdfUrl, motion) {
  clearModel();
  taskMotion = motion;
  taskProgress = 0; taskPlaying = false; taskAttached = false;
  taskEgg = null; taskAttachLink = null; taskEggRest = null; taskEggLocal = null;
  loadURDF(urdfUrl, (robot) => {
    currentRobot = robot;
    robotJoints = Object.values(robot.joints ?? {})
      .filter((j) => j.jointType && j.jointType !== 'fixed');
    taskAttachLink = robot.links?.[motion.attach_link] || null;
    // 蛋放"夹爪够得到的地方": 先把臂摆到抓取帧姿态, 读夹爪掌心真实世界坐标,
    // 蛋就摆那儿 —— 这就是免 IK 的取巧, 落点必然精确。
    taskEgg = makeEgg(motion.target || {});
    modelGroup.add(taskEgg);
    if (taskAttachLink) {
      applyTaskPose(taskAttachFrameT());
      // 蛋放在 TCP(指尖)再沿夹爪指向往外推一点, 留自然抓取间距, 不贴死掌心
      const tcp = new THREE.Vector3();
      taskAttachLink.getWorldPosition(tcp);
      const par = new THREE.Vector3();
      (taskAttachLink.parent || taskAttachLink).getWorldPosition(par);
      const fwd = tcp.clone().sub(par);
      const d = fwd.length();
      if (d > 1e-3) { fwd.multiplyScalar(1 / d); tcp.add(fwd.multiplyScalar(8)); }
      taskEgg.position.copy(tcp);
      taskEgg.updateMatrixWorld(true);
      taskEggRest = taskEgg.position.clone();
      taskAttachLink.updateMatrixWorld(true);
      taskEggLocal = taskAttachLink.worldToLocal(taskEgg.position.clone());
    }
    applyTaskProgress(0);                 // 回到起始姿态
    fitCameraTo(modelGroup, 1.2);
    // 复用装配面板当动作时间轴
    setupTaskTimeline();
    taskPlaying = true;
  });
}

function setupTaskTimeline() {
  const panel = document.getElementById('assembly-panel');
  if (panel) {
    panel.classList.remove('hidden');
    const label = document.getElementById('asm-current');
    if (label) label.textContent = '🥚 夹取演示';
    const parts = document.getElementById('asm-parts');
    if (parts) parts.innerHTML = '';
    const checks = document.getElementById('asm-checks');
    if (checks) checks.innerHTML = '';
  }
  if (asmSlider) asmSlider.value = 0;
  const btn = document.getElementById('btn-animate');
  if (btn) { btn.classList.remove('hidden'); btn.classList.add('active'); }
}

function animateTask(dt) {
  if (!taskPlaying || !taskMotion) return;
  let t = taskProgress + dt * 0.28;      // 全程约 3.5 秒
  if (t >= 1) { t = 0; }                  // 循环播放
  applyTaskProgress(t);
  if (asmSlider) asmSlider.value = Math.round(taskProgress * 1000);
}

// ============ 装配过程回放 ============
// 每个零件沿 insert_dir 的反方向退开一段距离作为"未装入"状态, 进度推进时
// 插值回到真实位置。零件的真实位置就是它建模时的全局坐标, 不需要求解变换。
const asmPanel = document.getElementById('assembly-panel');
const asmSlider = document.getElementById('asm-slider');
const asmPlayBtn = document.getElementById('asm-play');
const asmProgressText = document.getElementById('asm-progress-text');

function loadAssembly(url) {
  clearModel();
  const base = url.slice(0, url.lastIndexOf('/') + 1);
  fetch(url).then((r) => r.json()).then((doc) => {
    asmDoc = doc;
    const order = doc.order && doc.order.length
      ? doc.order : (doc.parts || []).map((p) => p.id);
    const byId = {};
    (doc.parts || []).forEach((p) => { byId[p.id] = p; });

    // 配合校验没过的零件要标出来 —— 校验结果只写在 JSON 里等于没做,
    // 看得见才会有人去修。
    const badIds = new Set((doc.mates || [])
      .filter((m) => m.verified === false).map((m) => m.a));
    // 干涉同理: 降级交付时(轮次用尽但只剩摆位重叠)面板只写"干涉 4 处"
    // 等于让用户自己去翻 JSON。逐件记下"和谁撞了", 行内直接点名。
    const hitWith = {};
    (((doc.checks || {}).interference) || []).forEach((h) => {
      (hitWith[h.a] = hitWith[h.a] || []).push(h.b);
      (hitWith[h.b] = hitWith[h.b] || []).push(h.a);
    });

    // 散开距离取整体尺寸的一半: 太小看不出过程, 太大零件飞出视野。
    const spread = assemblySpread(doc);
    let pending = 0;
    asmParts = [];

    order.forEach((id, i) => {
      const p = byId[id];
      if (!p || !p.mesh) return;
      pending += 1;
      new STLLoader().load(base + p.mesh, (geo) => {
        geo.computeVertexNormals();
        const mesh = new THREE.Mesh(geo, makePartMaterial(i, p.color));
        mesh.castShadow = true;
        const d = (doc.insert_dir || {})[id] || [0, 0, -1];
        // insert_dir 是"装入方向", 未装入状态在它的反方向上
        const offset = new THREE.Vector3(-d[0], -d[1], -d[2])
          .normalize().multiplyScalar(spread);
        modelGroup.add(mesh);
        asmParts.push({
          id, mesh, home: new THREE.Vector3(0, 0, 0), offset,
          desc: p.desc || id, volume: p.volume_mm3, bad: badIds.has(id),
          hits: hitWith[id] || [], index: i, color: p.color || null,
        });
        pending -= 1;
        if (pending === 0) onAssemblyReady();
      }, null, () => { pending -= 1; if (pending === 0) onAssemblyReady(); });
    });
    if (pending === 0) onAssemblyReady();
  }).catch(() => { asmPanel.classList.add('hidden'); });
}

function assemblySpread(doc) {
  let lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  (doc.parts || []).forEach((p) => {
    if (!p.bbox_min || !p.bbox_max) return;
    for (let k = 0; k < 3; k += 1) {
      lo[k] = Math.min(lo[k], p.bbox_min[k]);
      hi[k] = Math.max(hi[k], p.bbox_max[k]);
    }
  });
  const size = Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]);
  // 0.45 而不是 0.6: 取景改成按散开范围算之后, 散得越开完成态在画面里就越小。
  // 这个值下爆炸态零件之间仍分得清, 完成态还能占到半屏。
  return Number.isFinite(size) && size > 0 ? size * 0.45 : 40;
}

function onAssemblyReady() {
  asmParts.sort((a, b) => a.index - b.index);
  // 按**散开**形态取景。早先按装配完成态取景, 完成那一帧确实更大,
  // 代价是进度 0 时零件飞到视野外被裁掉 —— 而爆炸帧恰恰是"这是几个零件"
  // 唯一说得清的一帧, 裁掉它等于装配展示没了开头。
  applyAssemblyProgress(0);
  fitCameraTo(modelGroup, 1.12);   // 再留一点余量, 别被右侧面板压住
  applyAssemblyProgress(1);
  renderAssemblyPanel();
  asmPanel.classList.remove('hidden');
  document.getElementById('btn-assembly').classList.remove('hidden');
  // 加载完自动播一遍, 演示时不用再点
  asmProgress = 0;
  asmPlaying = true;
  asmPlayBtn.textContent = '⏸ 暂停';
}

function applyAssemblyProgress(t) {
  asmProgress = Math.max(0, Math.min(1, t));
  const n = asmParts.length || 1;
  asmParts.forEach((p, i) => {
    // 每个零件分到一个时间窗, 依次装入而不是一起飞回来
    const start = i / n, span = 1 / n;
    const local = Math.max(0, Math.min(1, (asmProgress - start) / span));
    const eased = local * local * (3 - 2 * local);   // smoothstep
    p.mesh.position.copy(p.offset.clone().multiplyScalar(1 - eased));
    // 零件始终可见: 未装入的停在散开位置半透明待命。早先按"轮到自己才显示"
    // 写, 结果进度 0 时画面全空 —— 爆炸视图恰恰是最该看清全貌的那一帧。
    p.mesh.visible = true;
    if (p.mesh.material) {
      p.mesh.material.transparent = eased < 0.999;
      p.mesh.material.opacity = 0.22 + 0.78 * eased;
    }
  });
  const done = Math.round(asmProgress * n);
  if (asmProgressText) asmProgressText.textContent = `${done} / ${n}`;
  // 播到谁就报谁的名字: 光有 "3/12" 不知道飞进来的是什么件
  const label = document.getElementById('asm-current');
  if (label) {
    if (asmProgress >= 1) label.textContent = '✓ 装配完成';
    else if (asmProgress <= 0) label.textContent = '爆炸视图（未开始装配）';
    else {
      const cur = asmParts[Math.min(n - 1, Math.floor(asmProgress * n))];
      label.textContent = cur ? `正在装入：${cur.desc}` : '';
    }
  }
  if (asmSlider && !asmSlider.matches(':active')) {
    asmSlider.value = String(Math.round(asmProgress * 1000));
  }
  highlightCurrentPart();
}

function highlightCurrentPart() {
  const n = asmParts.length || 1;
  const active = Math.min(n - 1, Math.floor(asmProgress * n));
  document.querySelectorAll('#asm-parts .asm-part').forEach((el, i) => {
    el.classList.toggle('active', i === active && asmProgress < 1);
    el.classList.toggle('placed', i < active || asmProgress >= 1);
  });
}

function renderAssemblyPanel() {
  const host = document.getElementById('asm-parts');
  if (!host) return;
  host.innerHTML = asmParts.map((p, i) => `
    <div class="asm-part${p.bad ? ' bad' : ''}${p.hits.length ? ' hit' : ''}" data-i="${i}">
      <span class="asm-dot" style="background:${p.color
        || `#${PART_COLORS[i % PART_COLORS.length].toString(16).padStart(6, '0')}`}"></span>
      <span class="asm-name">${esc(p.desc)}</span>
      <span class="asm-vol">${p.volume ? (p.volume / 1000).toFixed(1) + ' cm³' : ''}</span>
      ${p.bad ? '<span class="asm-warn" title="配合声明与实际几何对不上">⚠</span>' : ''}
      ${p.hits.length ? `<span class="asm-warn" title="与 ${esc(p.hits.join('、'))} 发生干涉，该处尺寸需复核">💥</span>` : ''}
    </div>`).join('');

  const checks = (asmDoc && asmDoc.checks) || {};
  const box = document.getElementById('asm-checks');
  if (!box) return;
  const bits = [];
  if (checks.mates_total) {
    const okMates = checks.mates_verified === checks.mates_total;
    bits.push(`<span class="${okMates ? 'ok' : 'warn'}">配合校验 ${checks.mates_verified}/${checks.mates_total}</span>`);
  }
  const hits = checks.interference || [];
  const pairs = hits.map((h) => `${h.a} × ${h.b}`).join('，');
  bits.push(hits.length
    ? `<span class="warn" title="${esc(pairs)}">干涉 ${hits.length} 处</span>`
    : '<span class="ok">无干涉</span>');
  const fits = (checks.press_fits || []).length;
  if (fits) bits.push(`<span class="ok" title="过盈量 <0.5mm 的压装配合，属设计意图">压装 ${fits} 处</span>`);
  box.innerHTML = bits.join('');
}

asmSlider?.addEventListener('input', () => {
  asmPlaying = false;
  asmPlayBtn.textContent = '▶ 播放';
  applyAssemblyProgress(Number(asmSlider.value) / 1000);
});
asmPlayBtn?.addEventListener('click', () => {
  if (asmProgress >= 1) asmProgress = 0;    // 播完再点就重播
  asmPlaying = !asmPlaying;
  asmPlayBtn.textContent = asmPlaying ? '⏸ 暂停' : '▶ 播放';
});
document.getElementById('asm-close')?.addEventListener('click', () => {
  asmPanel.classList.add('hidden');
});
document.getElementById('btn-assembly')?.addEventListener('click', () => {
  asmPanel.classList.toggle('hidden');
});

// 自动化测试钩子（同 __t2cModelGroup 的用意：让测试能确认零件真的进了场景、
// 且进度确实驱动了位移，而不是只看截图"像那么回事"）
window.__t2cLoadAssembly = loadAssembly;
window.__t2cLoadModel = loadModel;     // URDF/STL/GLB 单文件加载, 自动化测试用
window.__t2cRenderFiles = (files) => renderFiles(files);   // 走真实路由(测试用)
window.__t2cLoadTaskDemo = (url, motion) => loadTaskDemo(url, motion);
window.__t2cTaskState = () => ({
  hasEgg: !!taskEgg,
  attached: taskAttached,
  eggParentIsLink: !!(taskEgg && taskEgg.parent && taskEgg.parent === taskAttachLink),
  progress: taskProgress,
});
window.__t2cSetTaskProgress = (t) => { taskPlaying = false; applyTaskProgress(t); };
window.__t2cEggWorldPos = () => {
  if (!taskEgg) return null;
  const v = new THREE.Vector3();
  taskEgg.getWorldPosition(v);
  return { x: v.x, y: v.y, z: v.z };
};
window.__t2cRobotJoints = () => robotJoints.map((j) => j.name);
window.__t2cAssemblyParts = () => asmParts;
window.__t2cSetAssemblyProgress = (t) => { asmPlaying = false; applyAssemblyProgress(t); };
window.__t2cOverlayEvents = (evs) => updateOverlayFromEvents(evs);

// ============ 零件直播: 生成期间"看着零件一件件长出来" ============
// 数据源是 /api/progress 附带的 live 清单(cadkit.part() 登记瞬间导出的 STL)。
// 生成结束后 renderFiles → loadAssembly 会 clearModel 重建场景,
// 直播预览自然被正式装配回放替换, 不需要额外收尾。
// (状态变量声明在文件头部 asmParts 一带, 原因见那里的 TDZ 注释)

function clearLiveStream() {
  streamedIds = new Set();
  liveText = '';
  liveFading.length = 0;
  overlay.classList.remove('live');
}

function applyLiveParts(live) {
  if (!live || !Array.isArray(live.parts) || !live.parts.length) return;
  // 重试重置: 每轮重试开始时服务端清空清单, 条目比已加载的少 → 清场重播
  if (live.parts.length < streamedIds.size) {
    clearModel();
    streamedIds = new Set();
    liveFading.length = 0;
  }
  const fresh = live.parts.filter((p) => p && p.id && p.mesh && !streamedIds.has(p.id));
  // 首件到场才清掉上一个作品的静态展示, 之前一直保留旧模型可看
  if (fresh.length && !streamedIds.size) clearModel();
  fresh.forEach((p) => {
    streamedIds.add(p.id);
    new STLLoader().load(api(live.base + p.mesh), (geo) => {
      geo.computeVertexNormals();
      const mat = makePartMaterial(p.seq ?? 0);
      mat.transparent = true;
      mat.opacity = 0.15;            // 半透明渐入到实体(参考装配回放的透明度手法)
      const mesh = new THREE.Mesh(geo, mat);
      mesh.castShadow = true;
      modelGroup.add(mesh);
      liveFading.push(mesh);
      fitCameraTo(modelGroup, 1.15);
    });
  });
  // 浮层切"直播模式"(缩到底部横条, 不再遮住模型), 文案报进度
  overlay.classList.add('live');
  const last = live.parts[live.parts.length - 1];
  liveText = `已成型 ${live.parts.length} 个零件，最新：${last.desc || last.id}`;
}

function animateLiveFade(dt) {
  for (let i = liveFading.length - 1; i >= 0; i -= 1) {
    const m = liveFading[i];
    m.material.opacity = Math.min(1, m.material.opacity + dt * 1.4);
    if (m.material.opacity >= 1) {
      m.material.transparent = false;
      liveFading.splice(i, 1);
    }
  }
}

// 自动化测试钩子: 直接喂伪造的 live 数据, 不用等几分钟的真实生成
window.__t2cApplyLive = applyLiveParts;
window.__t2cStreamedCount = () => streamedIds.size;

function animateAssembly(dt) {
  if (!asmPlaying || !asmParts.length) return;
  applyAssemblyProgress(asmProgress + dt * 0.35);   // 全程约 3 秒
  if (asmProgress >= 1) {
    asmPlaying = false;
    asmPlayBtn.textContent = '▶ 播放';
  }
}

function animateRobot(dt) {
  if (!robotAnimating || !currentRobot) return;
  robotClock += dt;
  robotJoints.forEach((j, i) => {
    let lo = j.limit ? Number(j.limit.lower) : 0;
    let hi = j.limit ? Number(j.limit.upper) : 0;
    if (!Number.isFinite(lo) || !Number.isFinite(hi) || lo === hi) { lo = -0.8; hi = 0.8; }
    const mid = (lo + hi) / 2;
    const amp = (hi - lo) / 2 * 0.85;
    j.setJointValue(mid + amp * Math.sin(robotClock * 1.1 + i * 0.9));
  });
}

// ============ 工具条 ============
let wireframe = false;
document.getElementById('btn-wireframe').addEventListener('click', (e) => {
  wireframe = !wireframe;
  e.target.classList.toggle('active', wireframe);
  modelGroup.traverse((o) => { if (o.isMesh) o.material.wireframe = wireframe; });
});
document.getElementById('btn-reset').addEventListener('click', () => fitCameraTo(modelGroup));
document.getElementById('btn-rotate').addEventListener('click', (e) => {
  controls.autoRotate = !controls.autoRotate;
  controls.autoRotateSpeed = 1.6;
  e.target.classList.toggle('active', controls.autoRotate);
});
document.getElementById('btn-animate').addEventListener('click', (e) => {
  robotAnimating = !robotAnimating;
  e.target.classList.toggle('active', robotAnimating);
});

// ============ 浮动对话窗口: 标题栏拖动 + 原生右下角缩放 ============
const chatCard = document.getElementById('chat-card');
const chatTitle = document.getElementById('chat-title');
const chatFloatBtn = document.getElementById('chat-float');

function setChatFloating(on, rect) {
  chatCard.classList.toggle('floating', on);
  chatFloatBtn.textContent = on ? '⇲' : '⇱';
  chatFloatBtn.title = on ? '停靠回面板' : '浮动为独立窗口';
  if (on) {
    const r = rect || { x: window.innerWidth - 460, y: 80, w: 420, h: 480 };
    chatCard.style.left = `${r.x}px`;
    chatCard.style.top = `${r.y}px`;
    chatCard.style.width = `${r.w}px`;
    chatCard.style.height = `${r.h}px`;
  } else {
    chatCard.style.cssText = '';
  }
  saveChatFloat();
}

function saveChatFloat() {
  try {
    const on = chatCard.classList.contains('floating');
    const b = chatCard.getBoundingClientRect();
    localStorage.setItem('t2c.chatFloat',
      JSON.stringify({ on, x: b.x, y: b.y, w: b.width, h: b.height }));
  } catch { /* ignore */ }
}

chatFloatBtn.addEventListener('click', () => setChatFloating(!chatCard.classList.contains('floating')));

chatTitle.addEventListener('pointerdown', (e) => {
  if (!chatCard.classList.contains('floating') || e.target === chatFloatBtn) return;
  e.preventDefault();
  const start = chatCard.getBoundingClientRect();
  const ox = e.clientX - start.x;
  const oy = e.clientY - start.y;
  chatTitle.setPointerCapture(e.pointerId);
  const move = (ev) => {
    chatCard.style.left = `${Math.min(window.innerWidth - 120, Math.max(0, ev.clientX - ox))}px`;
    chatCard.style.top = `${Math.min(window.innerHeight - 60, Math.max(0, ev.clientY - oy))}px`;
  };
  const up = (ev) => {
    chatTitle.releasePointerCapture(ev.pointerId);
    chatTitle.removeEventListener('pointermove', move);
    chatTitle.removeEventListener('pointerup', up);
    saveChatFloat();
  };
  chatTitle.addEventListener('pointermove', move);
  chatTitle.addEventListener('pointerup', up);
});

try {
  const saved = JSON.parse(localStorage.getItem('t2c.chatFloat') || 'null');
  if (saved && saved.on) setChatFloating(true, saved);
} catch { /* ignore */ }

// ============ 引擎标识: 后端可切 Claude/Codex, 文案跟着真实引擎走 ============
let engineLabel = 'AI';
fetch(api('/api/meta')).then((r) => (r.ok ? r.json() : null)).then((m) => {
  if (!m || !m.engine) return;
  engineLabel = { claude: 'Claude', codex: 'Codex' }[m.engine] || 'AI';
  const sub = document.querySelector('.brand .subtitle');
  if (sub) sub.textContent = sub.textContent.replace(/^[^·]+·/, `${engineLabel} 引擎 ·`);
}).catch(() => { /* 拿不到就保持中性文案 */ });

// ============ 对话 ============
const messagesEl = document.getElementById('messages');
const form = document.getElementById('chat-form');
const input = document.getElementById('chat-input');
const sendBtn = document.getElementById('chat-send');
const overlay = document.getElementById('viewer-overlay');
const overlayText = document.getElementById('overlay-text');
const phasePill = document.getElementById('phase-pill');
const specCard = document.getElementById('spec-card');
const specBody = document.getElementById('spec-body');
const downloadLinks = document.getElementById('download-links');
const modelHistory = document.getElementById('model-history');

let sessionId = null;
let activeModelId = null;

// ============ 流程演示抽屉: 与后台 agent 执行实时同步 ============
const flowDrawer = document.getElementById('flow-drawer');
const flowFrame = document.getElementById('flow-frame');
flowFrame.src = api('/explainer/?embed=1');   // 经 api() 拼前缀, 反代子路径下同样可用
const flowLive = document.getElementById('flow-live');
let flowUserClosed = false;   // 用户手动关过就不再自动弹出
let flowRound = 0;            // 0=首轮(澄清场景), 之后走生成场景
let flowScenario = 'clarify';
let flowStep = 0;
let flowPollTimer = null;
let flowEventCursor = 0;

// 进度事件 -> (场景, 步号) 映射。事件名必须与后端 push() 的实际取值一致:
//   规划阶段 planner:request/response、write:planner.json
//   生成阶段 codex:request/response、write:build_model.py、bash:build/validate
// 场景切换由 codex:request(生成阶段的首个事件) 触发。
const FLOW_EV_MAP = {
  clarify: {
    round_start: 1, query_start: 2, 'planner:request': 3,
    'planner:response': 5, 'write:planner.json': 6,
  },
  generate: {
    round_start: 1, query_start: 2, 'planner:request': 3,
    'planner:response': 3, 'write:planner.json': 3,
    'codex:request': 4, 'codex:response': 5, 'write:build_model.py': 5,
    'bash:build': 6, 'bash:validate': 7, 'write:result.json': 7,
  },
};

function flowPost(msg) {
  flowFrame?.contentWindow?.postMessage({ source: 'text2cad', ...msg }, '*');
}

function flowGoto(scenario, step) {
  if (scenario === flowScenario && step <= flowStep) return; // 只前进, 幂等
  flowScenario = scenario;
  flowStep = step;
  flowPost({ type: 'goto', scenario, step });
}

function flowOpen(auto) {
  if (auto && flowUserClosed) return;
  flowDrawer.classList.remove('hidden');
}

document.getElementById('btn-flow').addEventListener('click', () => {
  flowUserClosed = false;
  flowDrawer.classList.toggle('hidden');
});

// 抽屉放大/还原: 纯 class 切换, iframe 不重载、讲解进度不丢
const flowMaxBtn = document.getElementById('flow-max');
function flowToggleMax() {
  const on = flowDrawer.classList.toggle('maximized');
  flowMaxBtn.textContent = on ? '🗗' : '⛶';
}
flowMaxBtn.addEventListener('click', flowToggleMax);
window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && flowDrawer.classList.contains('maximized')) flowToggleMax();
});
// 反向协议: iframe 里的 ⛶/F 请求父窗口放大抽屉
window.addEventListener('message', (e) => {
  const d = e.data;
  if (!d || d.source !== 'text2cad-explainer') return;
  if (d.type === 'fullscreen') {
    flowDrawer.classList.remove('hidden');
    flowToggleMax();
  }
});

document.getElementById('flow-close').addEventListener('click', () => {
  flowUserClosed = true;
  flowDrawer.classList.add('hidden');
  if (flowDrawer.classList.contains('maximized')) flowToggleMax(); // 下次打开不残留放大态
});

function flowApplyEvents(events) {
  for (; flowEventCursor < events.length; flowEventCursor++) {
    const ev = events[flowEventCursor];
    if (ev === 'codex:request' && flowScenario !== 'generate') {
      flowScenario = 'generate'; // 后台已进入生成阶段, 切场景
      flowStep = 0;
    }
    const step = FLOW_EV_MAP[flowScenario][ev];
    if (step) flowGoto(flowScenario, step);
  }
  updateOverlayFromEvents(events);
}

// 主浮层实时状态。单轮建模 44~444 秒、装配件最多 5 轮, 一句静态的
// "可能需要几分钟"会让人以为卡死了 —— 进度事件本来就在轮询, 直接播出来。
const STAGE_TEXT = {
  'codex:request': '在推演结构与写建模代码…',
  'codex:response': '已产出建模代码',
  'write:build_model.py': '已产出建模代码',
  'bash:build': '在执行建模代码（布尔运算与精加工）…',
  'bash:validate': '在校验几何（水密性 / 配合 / 干涉）…',
};

function updateOverlayFromEvents(events) {
  if (overlay.classList.contains('hidden')) return;
  const attempts = events.filter((e) => e === 'codex:request').length;
  const built = events.some((e) => e === 'bash:build');
  const suffix = liveText ? `；${liveText}` : '';   // 直播状态追加在文案末尾
  if (!built) {
    // 还没进建模, 是澄清/规划轮
    overlayText.textContent = `${engineLabel.toUpperCase()} 正在理解需求、拟定方案…（约需一分钟）${suffix}`;
    return;
  }
  let stage = '';
  for (let i = events.length - 1; i >= 0; i -= 1) {
    if (STAGE_TEXT[events[i]]) { stage = STAGE_TEXT[events[i]]; break; }
  }
  if (!stage) return;
  const head = attempts > 1 ? `第 ${attempts} 轮：` : `${engineLabel.toUpperCase()} `;
  const note = attempts > 1
    ? '（上一轮校验未通过，带着报错在修）'
    : '（建模与校验可能需要几分钟）';
  overlayText.textContent = `${head}${stage}${note}${suffix}`;
}

// ============ Codex 输出直播面板: 可折叠, 打字机式流出 ============
// 数据源是 /api/progress 附带的 stream 增量(后端按字符偏移切片)。轮询 1.5s
// 一批, 直接整批塞进面板会"一坨一坨"跳; 所以进队列, rAF 按帧吐字——
// 积压越多每帧吐得越多, 观感流动又保证追得上。
let streamOffset = 0;      // 已从服务端消费的字符偏移
let streamQueue = '';      // 已收到、未吐到屏幕的字符
let streamPanel = null;    // 当前轮的面板 { root, body }
let streamRAF = null;

function streamBegin() {
  streamOffset = 0;
  streamQueue = '';
  const root = document.createElement('div');
  root.className = 'stream-block open';
  const head = document.createElement('button');
  head.type = 'button';
  head.className = 'stream-head';
  head.innerHTML = `<span class="stream-caret">▸</span>${engineLabel} 实时输出`
    + '<span class="stream-dot" title="生成中"></span>';
  const body = document.createElement('pre');
  body.className = 'stream-body';
  head.addEventListener('click', () => root.classList.toggle('open'));
  root.appendChild(head);
  root.appendChild(body);
  messagesEl.appendChild(root);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  streamPanel = { root, body };
}

function streamFeed(stream) {
  if (!stream || !streamPanel) return;
  if (stream.from < streamOffset) {
    // 服务端偏移回退(重启/新轮从头重放): 清面板按新时间线走
    streamPanel.body.textContent = '';
    streamQueue = '';
  }
  if (stream.text) streamQueue += stream.text;
  streamOffset = stream.len;
  if (!streamRAF && streamQueue) streamDrain();
}

function streamDrain() {
  streamRAF = requestAnimationFrame(() => {
    streamRAF = null;
    if (!streamPanel || !streamQueue) return;
    const n = Math.max(2, Math.ceil(streamQueue.length / 40));
    const body = streamPanel.body;
    const nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 48;
    body.textContent += streamQueue.slice(0, n);
    streamQueue = streamQueue.slice(n);
    if (nearBottom) body.scrollTop = body.scrollHeight;   // 用户上翻阅读时不打扰
    if (streamQueue) streamDrain();
  });
}

function streamEnd() {
  if (!streamPanel) return;
  const panel = streamPanel;
  const from = streamOffset;
  streamPanel = null;
  if (streamRAF) { cancelAnimationFrame(streamRAF); streamRAF = null; }

  const finish = (extra) => {
    const rest = streamQueue + (extra || '');
    streamQueue = '';
    if (rest) panel.body.textContent += rest;
    if (!panel.body.textContent.trim()) { panel.root.remove(); return; }
    panel.root.classList.remove('open');   // 轮次结束自动折叠, 点头部可回看
    panel.root.classList.add('done');
  };
  // 轮询定时器已停, 最后一段输出可能还没取回——补拉一次尾巴再折叠
  fetch(api(`/api/progress/${sessionId}?stream_from=${from}`))
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => finish(d && d.stream && d.stream.from === from ? d.stream.text : ''))
    .catch(() => finish(''));
}

function flowStartRound() {
  flowRound += 1;
  flowScenario = flowRound === 1 ? 'clarify' : 'generate';
  flowStep = 0;
  flowEventCursor = 0;
  clearLiveStream();
  streamBegin();
  flowOpen(true);
  flowLive.classList.remove('hidden');
  flowPost({ type: 'reset' });
  flowGoto(flowScenario, 1);
  flowPollTimer = setInterval(async () => {
    try {
      const r = await fetch(api(`/api/progress/${sessionId}?stream_from=${streamOffset}`));
      if (!r.ok) return;
      const data = await r.json();
      // 先处理直播(更新 liveText), 再应用事件(重绘浮层文案时能带上直播状态)
      applyLiveParts(data.live);
      flowApplyEvents(data.events || []);
      streamFeed(data.stream);
    } catch { /* 轮询失败不打断主流程 */ }
  }, 1500);
}

function flowEndRound(phase) {
  if (flowPollTimer) { clearInterval(flowPollTimer); flowPollTimer = null; }
  streamEnd();
  overlay.classList.remove('live');
  flowLive.classList.add('hidden');
  if (phase === 'clarifying' || phase === 'confirming') flowGoto(flowScenario, flowScenario === 'clarify' ? 7 : 3);
  else if (phase === 'done') flowGoto('generate', 8);
  else if (phase === 'failed') flowGoto('generate', 7);
}

function randomSid() {
  return Array.from(crypto.getRandomValues(new Uint8Array(6)))
    .map((b) => b.toString(16).padStart(2, '0')).join('');
}

const PHASE_TEXT = {
  clarifying: '澄清需求中', plan_review: '方案待确认', generating: '生成模型中',
  done: '生成完成', failed: '生成失败',
};

function addMsg(text, cls, imageUrl) {
  const div = document.createElement('div');
  div.className = `msg ${cls}`;
  div.textContent = text;
  if (imageUrl) {
    const img = document.createElement('img');
    img.className = 'msg-image';
    img.src = imageUrl;
    div.appendChild(img);
  }
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return div;
}

// ============ 参考图片: 附件按钮 + 粘贴, 压缩后随消息发送 ============
const attachBtn = document.getElementById('chat-attach');
const fileInput = document.getElementById('chat-file');
const attachPreview = document.getElementById('attach-preview');
const attachThumb = document.getElementById('attach-thumb');
const attachRemove = document.getElementById('attach-remove');
let pendingImage = null;   // data URL, 随下一条消息发出
let pendingImageJob = null; // 进行中的压缩任务: 选图后立刻点发送也不能把图弄丢

function compressImage(file) {
  // canvas 重绘: 最长边 ≤1024, JPEG q=0.85 —— 网关按 token 计图, 原图没必要
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      const scale = Math.min(1, 1024 / Math.max(img.width, img.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(img.width * scale));
      canvas.height = Math.max(1, Math.round(img.height * scale));
      canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
      resolve(canvas.toDataURL('image/jpeg', 0.85));
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片解码失败')); };
    img.src = url;
  });
}

function setPendingImage(dataUrl) {
  pendingImage = dataUrl;
  attachThumb.src = dataUrl || '';
  attachPreview.classList.toggle('hidden', !dataUrl);
}

async function acceptImageFile(file) {
  if (!file || !/^image\/(png|jpeg|webp)$/.test(file.type)) {
    addMsg('仅支持 png / jpg / webp 图片', 'status');
    return;
  }
  const job = compressImage(file);
  const wrapped = job.catch(() => null);
  pendingImageJob = wrapped;
  wrapped.finally(() => { if (pendingImageJob === wrapped) pendingImageJob = null; });
  try {
    setPendingImage(await job);
  } catch {
    addMsg('图片读取失败，换一张试试', 'status');
  }
}

// 拖图进对话卡也能发: 拖拽是发图最自然的手势, 不能只有按钮和粘贴
chatCard.addEventListener('dragover', (e) => {
  if ([...(e.dataTransfer?.items || [])].some((i) => i.kind === 'file')) {
    e.preventDefault();
    chatCard.classList.add('dropping');
  }
});
chatCard.addEventListener('dragleave', (e) => {
  if (!chatCard.contains(e.relatedTarget)) chatCard.classList.remove('dropping');
});
chatCard.addEventListener('drop', (e) => {
  e.preventDefault();
  chatCard.classList.remove('dropping');
  const file = [...(e.dataTransfer?.files || [])].find((f) => f.type.startsWith('image/'));
  if (file) acceptImageFile(file);
});

// ============ 输出类型选择: 自动/静态/组装/动态 ============
// 'auto' 不传 hint(规划器自行判断, 与旧版行为一致); 其余作为强偏好传给后端。
let outputMode = 'auto';
document.querySelectorAll('#mode-row .mode-chip').forEach((chip) => {
  chip.addEventListener('click', () => {
    outputMode = chip.dataset.mode;
    document.querySelectorAll('#mode-row .mode-chip')
      .forEach((c) => c.classList.toggle('active', c === chip));
  });
});

attachBtn.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', () => {
  acceptImageFile(fileInput.files[0]);
  fileInput.value = '';          // 同一文件可重复选择
});
attachRemove.addEventListener('click', () => setPendingImage(null));
input.addEventListener('paste', (e) => {
  const item = [...(e.clipboardData?.items || [])].find((i) => i.type.startsWith('image/'));
  if (item) { e.preventDefault(); acceptImageFile(item.getAsFile()); }
});

function esc(s) {
  return String(s ?? '').replace(/[&<>"]/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

// 参数卡: 展示模型自己拍板的细节(assumptions)与最终方案参数。
// assumptions 是"少问用户"的前提 —— 必须让用户看得见、能推翻。
function renderSpec(data) {
  if (!data || (!data.plan && !(data.assumptions || []).length)) return;
  specCard.classList.remove('hidden');
  document.getElementById('split-h').classList.remove('hidden');
  try {
    const h = localStorage.getItem('t2c.specH');
    if (h && !specCard.style.height) {
      specCard.style.height = h;
      specCard.style.maxHeight = 'none';
      specCard.style.flex = '0 0 auto';
    }
  } catch { /* ignore */ }

  const plan = data.plan;
  planColors.single = (plan && (plan.color
    || ((plan.palette || [])[0] ?? null))) || null;
  const paletteRow = plan && (plan.palette || []).length
    ? `<div class="palette-row">${plan.palette.map((c) => (
      /^#[0-9A-Fa-f]{6}$/.test(c)
        ? `<span class="swatch" style="background:${esc(c)}" title="${esc(c)}"></span>` : ''
    )).join('')}<span class="palette-label">图片配色</span></div>`
    : '';
  // 参数可编辑: 数值参数给 input, 非数值(字符串/布尔)保持只读——
  // 让用户改 "material": "aluminum" 这种没有意义, 反而会让模型收到矛盾输入。
  const rows = plan
    ? Object.entries(plan.parameters || {}).map(([k, v]) => {
      const num = typeof v === 'number' || (typeof v === 'string' && v.trim() !== '' && !isNaN(Number(v)));
      if (!num) return `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`;
      return `<tr><td>${esc(k)}</td><td>`
        + `<input class="param-input" data-key="${esc(k)}" data-orig="${esc(v)}" `
        + `type="number" step="any" value="${esc(v)}"></td></tr>`;
    }).join('')
    : '';
  const head = `<tr><td>物体</td><td>${esc(data.label || '-')}</td></tr>`
    + (plan ? `<tr><td>方案</td><td>${esc(plan.summary)}</td></tr>` : '');

  const decided = (data.assumptions || []).length
    ? `<div class="decided-title">已为你决定的细节（可在对话里要求修改）</div>`
      + data.assumptions.map((a) => `<div class="decided">◦ <b>${esc(a.topic)}</b>: `
        + `${esc(a.decision)}<small>${esc(a.reason || '')}</small></div>`).join('')
    : '';

  const steps = plan && (plan.steps || []).length
    ? `<div class="spec-plan"><div class="spec-plan-title">建模步骤</div>${
      plan.steps.map((s, i) => `<div class="spec-plan-step">${i + 1}. ${esc(s)}</div>`).join('')}</div>`
    : '';
  const risks = plan && (plan.risks || []).length
    ? `<div class="spec-plan"><div class="spec-plan-title">已知风险</div>${
      plan.risks.map((r) => `<div class="spec-plan-step">· ${esc(r)}</div>`).join('')}</div>`
    : '';

  // 只有已经生成出模型才给调参入口: 方案评审阶段还没有可复用的作品,
  // 这时候摆一个"重新生成"按钮, 点下去必然失败。
  const built = (data.result || {}).status === 'ok';
  const tuner = built && plan && Object.keys(plan.parameters || {}).length
    ? `<div class="param-tuner">
         <div class="param-tuner-title">调整尺寸后重新生成</div>
         <div class="param-scale">
           <span>整体缩放</span>
           <button class="scale-btn" data-scale="0.5">×0.5</button>
           <button class="scale-btn" data-scale="0.8">×0.8</button>
           <button class="scale-btn" data-scale="1.25">×1.25</button>
           <button class="scale-btn" data-scale="2">×2</button>
           <button class="scale-btn ghost" data-scale="reset">还原</button>
         </div>
         <div class="param-actions">
           <button id="btn-rebuild">按新参数重新生成</button>
           <small id="rebuild-hint">只改尺寸，不重新问你问题</small>
         </div>
       </div>`
    : '';

  specBody.innerHTML = `${paletteRow}<table>${head}${rows}</table>${tuner}${decided}${steps}${risks}`;
  bindParamTuner();
}

// 缩放只作用于长度类参数。数量(孔数/齿数)、角度、比例跟着放大是错的——
// 6 个螺栓孔缩放 0.5 倍不会变成 3 个孔, 齿轮模数×2 也不等于齿数×2。
const NON_SCALABLE = /(count|number|num_|_n$|angle|deg|ratio|teeth|tooth|modulus|module|pitch_angle)/i;

function isScalable(key) {
  return !NON_SCALABLE.test(key);
}

function bindParamTuner() {
  const inputs = () => Array.from(specBody.querySelectorAll('.param-input'));

  specBody.querySelectorAll('.scale-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const mode = btn.dataset.scale;
      inputs().forEach((el) => {
        const orig = Number(el.dataset.orig);
        if (!isFinite(orig)) return;
        if (mode === 'reset') { el.value = el.dataset.orig; el.classList.remove('changed'); return; }
        if (!isScalable(el.dataset.key)) return;   // 数量/角度类不跟着缩放
        const next = orig * Number(mode);
        el.value = Number(next.toFixed(4));
        el.classList.add('changed');
      });
      updateRebuildHint();
    });
  });

  specBody.querySelectorAll('.param-input').forEach((el) => {
    el.addEventListener('input', () => {
      el.classList.toggle('changed', el.value !== el.dataset.orig);
      updateRebuildHint();
    });
  });

  const btn = document.getElementById('btn-rebuild');
  if (btn) btn.addEventListener('click', doRebuild);
  updateRebuildHint();
}

function collectChangedParams() {
  const out = {};
  specBody.querySelectorAll('.param-input').forEach((el) => {
    if (el.value !== el.dataset.orig && el.value.trim() !== '') out[el.dataset.key] = Number(el.value);
  });
  return out;
}

function updateRebuildHint() {
  const hint = document.getElementById('rebuild-hint');
  if (!hint) return;
  const n = Object.keys(collectChangedParams()).length;
  hint.textContent = n ? `${n} 个参数已改动` : '只改尺寸，不重新问你问题';
  hint.classList.toggle('active', n > 0);
}

async function doRebuild() {
  const changed = collectChangedParams();
  if (!Object.keys(changed).length) {
    addMsg('参数没有改动。先改几个尺寸，或者点上面的整体缩放。', 'agent question');
    return;
  }
  if (!activeModelId || !sessionId) {
    addMsg('还没有可复用的作品，先生成一个模型。', 'agent question');
    return;
  }

  const btn = document.getElementById('btn-rebuild');
  if (btn) { btn.disabled = true; btn.textContent = '生成中…'; }
  sendBtn.disabled = true;
  overlay.classList.remove('hidden');
  overlayText.textContent = '正在按新参数重新生成…（跳过提问，只跑一次建模）';
  const summary = Object.entries(changed).map(([k, v]) => `${k}=${v}`).join('、');
  addMsg(`按新参数重新生成：${summary}`, 'user');
  const thinking = addMsg('…', 'status');
  flowStartRound();

  try {
    const data = await requestRound('/api/rebuild',
      { session_id: sessionId, object_id: activeModelId, parameters: changed });
    flowEndRound(data.phase);
    phasePill.textContent = PHASE_TEXT[data.phase] || data.phase;
    phasePill.className = `pill ${data.phase}`;
    addMsg(data.reply || '(无回复)', 'agent');
    renderSpec(data);
    renderModelHistory(data.models || [], data.active_model_id);
    if (data.files && data.files.length) renderFiles(data.files);
  } catch (err) {
    flowEndRound('');
    addMsg(`重新生成失败: ${err.message}`, 'agent question');
  } finally {
    thinking.remove();
    sendBtn.disabled = false;
    overlay.classList.add('hidden');
    overlay.classList.remove('live');
    if (btn) { btn.disabled = false; btn.textContent = '按新参数重新生成'; }
  }
}

function renderFiles(files) {
  downloadLinks.innerHTML = files
    .map((f) => `<a href="${api(f)}" download>${f.split('/').pop()}</a>`).join('');
  const urdf = files.find((f) => f.endsWith('.urdf'));
  const stl = files.find((f) => f.endsWith('model.stl')) || files.find((f) => f.endsWith('.stl'));
  const glb = files.find((f) => f.endsWith('.glb'));
  const asm = files.find((f) => f.endsWith('assembly.json'));
  const motion = files.find((f) => f.endsWith('motion.json'));
  // 任务演示(夹取)最优先: motion.json + URDF → 编排动作 + 目标物挂接。
  // 其次 URDF 优先于 assembly.json —— 可动件(机械臂/连杆)两者都会导出, 但关节摆动
  // 才是它的意义所在。之前 assembly 优先, 可动件被当静态装配加载, 关节动不了
  // (用户报"不能摆动"就是这个)。静态装配没有 URDF, 自然落到 assembly 分支。
  if (motion && urdf) {
    fetch(api(motion)).then((r) => (r.ok ? r.json() : null)).then((m) => {
      if (m) loadTaskDemo(api(urdf), m);
      else loadModel(api(urdf));          // motion 取回失败 → 退化为普通可动件
    }).catch(() => loadModel(api(urdf)));
  } else if (urdf) loadModel(api(urdf));  // 可动件: 关节模型, 能摆动
  else if (asm) loadAssembly(api(asm));   // 静态装配: 逐件加载, 播装配过程
  else if (glb) loadModel(api(glb));
  else if (stl) loadModel(api(stl));
}

function renderModelHistory(models, selectedId) {
  if (!models || !models.length) {
    modelHistory.innerHTML = '<div class="shelf-empty">等待第一个模型...</div>';
    return;
  }
  activeModelId = selectedId || activeModelId || models[models.length - 1].id;
  modelHistory.innerHTML = '';
  models.forEach((model, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = `model-ticket ${model.id === activeModelId ? 'active' : ''}`;
    const articulated = model.kind === 'articulated';
    const icon = articulated ? '🦾' : '🧊';
    button.innerHTML = `<span class="ticket-index">0${index + 1}</span><span class="ticket-icon">${icon}</span>`
      + `<span><b>${esc(model.label)}</b><small>${articulated ? '可动模型' : '静态实体'}</small></span>`;
    button.addEventListener('click', () => {
      activeModelId = model.id;
      renderModelHistory(models, model.id);
      renderSpec(model.planner);
      renderFiles(model.files || []);
      phasePill.textContent = `正在查看 · ${model.label}`;
    });
    modelHistory.appendChild(button);
  });
}

// ============ 问题卡: 选项 / 自定义 / 跳过 ============
// 每个问题都提供三条路径: 点推荐或其他选项、自己填、跳过(采用推荐项)。
// 回传的是结构化 answers, 后端不再靠关键词猜用户选了什么。
function renderQuestions(questions) {
  if (!questions || !questions.length) return;

  const block = document.createElement('div');
  block.className = 'qblock';
  const picked = new Map();   // question_id -> answer 对象

  const submit = document.createElement('button');
  submit.type = 'button';
  submit.className = 'qsubmit';

  function refreshSubmit() {
    const done = picked.size;
    submit.textContent = done < questions.length
      ? `还有 ${questions.length - done} 题未作答`
      : (questions.length === 1 ? '提交' : `提交 ${done} 项回答`);
    submit.disabled = done < questions.length;
  }

  questions.forEach((q) => {
    const card = document.createElement('div');
    card.className = 'qcard';
    card.innerHTML = `<div class="qtitle">${esc(q.question)}</div>`
      + `<div class="qwhy">${esc(q.why)}</div>`;

    const opts = document.createElement('div');
    opts.className = 'qopts';

    // 推荐项排在最前, 用户第一眼看到的就是我们建议的答案。
    const ordered = [...(q.options || [])].sort(
      (a, b) => (b.recommended ? 1 : 0) - (a.recommended ? 1 : 0));

    const clearActive = () => {
      card.querySelectorAll('.qopt, .qskip').forEach((n) => n.classList.remove('active'));
      const box = card.querySelector('.qcustom input');
      if (box) box.classList.remove('active');
    };

    ordered.forEach((opt) => {
      const el = document.createElement('button');
      el.type = 'button';
      el.className = `qopt${opt.recommended ? ' recommended' : ''}`;
      el.innerHTML = `<div class="qopt-head">${esc(opt.label)}`
        + `${opt.recommended ? '<span class="qbadge">推荐</span>' : ''}</div>`
        + `<div class="qopt-detail">${esc(opt.detail)}</div>`
        + (opt.recommended && opt.reason
          ? `<div class="qopt-reason">${esc(opt.reason)}</div>` : '');
      el.addEventListener('click', () => {
        if (sendBtn.disabled) return;
        clearActive();
        el.classList.add('active');
        const box = card.querySelector('.qcustom input');
        if (box) box.value = '';
        picked.set(q.id, { question_id: q.id, type: 'option', option_id: opt.id });
        refreshSubmit();
      });
      opts.appendChild(el);
    });
    card.appendChild(opts);

    if (q.allow_custom !== false) {
      const wrap = document.createElement('div');
      wrap.className = 'qcustom';
      const box = document.createElement('input');
      box.type = 'text';
      box.placeholder = q.custom_hint || '或者自己填写…';
      box.addEventListener('input', () => {
        if (!box.value.trim()) {
          picked.delete(q.id);
          box.classList.remove('active');
        } else {
          clearActive();
          box.classList.add('active');
          picked.set(q.id, { question_id: q.id, type: 'custom', text: box.value.trim() });
        }
        refreshSubmit();
      });
      wrap.appendChild(box);
      card.appendChild(wrap);
    }

    if (q.allow_skip !== false) {
      const skip = document.createElement('button');
      skip.type = 'button';
      skip.className = 'qskip';
      skip.textContent = '跳过这题（采用推荐项）';
      skip.addEventListener('click', () => {
        if (sendBtn.disabled) return;
        clearActive();
        skip.classList.add('active');
        const box = card.querySelector('.qcustom input');
        if (box) box.value = '';
        picked.set(q.id, { question_id: q.id, type: 'skip' });
        refreshSubmit();
      });
      card.appendChild(skip);
    }

    block.appendChild(card);
  });

  submit.addEventListener('click', () => {
    if (sendBtn.disabled || picked.size < questions.length) return;
    block.querySelectorAll('button, input').forEach((n) => { n.disabled = true; });
    block.classList.add('answered');
    sendAnswers([...picked.values()], questions);
  });
  refreshSubmit();
  block.appendChild(submit);

  messagesEl.appendChild(block);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

// 把结构化回答翻译成一句人话回显到对话流, 用户能看见自己选了什么。
function summarizeAnswers(answers, questions) {
  const byId = new Map(questions.map((q) => [q.id, q]));
  return answers.map((a) => {
    const q = byId.get(a.question_id);
    if (!q) return '';
    if (a.type === 'custom') return `${q.question} → ${a.text}`;
    if (a.type === 'skip') {
      const rec = (q.options || []).find((o) => o.recommended);
      return `${q.question} → 跳过（采用推荐：${rec ? rec.label : '推荐项'}）`;
    }
    const opt = (q.options || []).find((o) => o.id === a.option_id);
    return `${q.question} → ${opt ? opt.label : a.option_id}`;
  }).filter(Boolean).join('\n');
}

function sendAnswers(answers, questions) {
  send('', answers, summarizeAnswers(answers, questions));
}

function sendText(text) {
  if (!text) return;
  send(text, [], text);
}

// ============ 后台轮次: POST 断了也能凭 token 取回结果 ============
// 病根是一轮生成最坏 30+ 分钟, 反代/浏览器早把 POST 连接掐了。现在服务端把
// 生成跑在后台任务里: 快轮次直接返回, 慢轮次返回 pending; 无论连接死没死,
// 前端都能凭本轮的 round_token 轮询 /api/result 取回结果。
const RESULT_POLL_MS = 2000;
const RESULT_POLL_MAX_MS = 40 * 60 * 1000;   // 覆盖 5 轮 ×（生成+建模）的最坏情况

async function pollRoundResult(token) {
  const deadline = Date.now() + RESULT_POLL_MAX_MS;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, RESULT_POLL_MS));
    try {
      const r = await fetch(api(`/api/result/${sessionId}/${token}`));
      if (r.status === 200) return await r.json();
      // 202 = 还没好; 其他状态也继续等（服务器可能正在重启）
    } catch { /* 网络抖动, 继续轮询 */ }
  }
  throw new Error('等待生成结果超时（40 分钟）');
}

async function requestRound(path, body) {
  const token = randomSid() + randomSid();   // 24 位 hex, 与 sid 同一套白名单
  let resp = null;
  try {
    resp = await fetch(api(path), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...body, round_token: token }),
    });
  } catch {
    resp = null;   // 连接被掐断 → 生成还在后台跑, 凭 token 取回
  }
  if (resp && !resp.ok) {
    // 分两种: 我们后端的报错是 JSON + detail(参数非法/该轮已失败), 直接抛;
    // 反代网关的 502/504 是它自己的 HTML 错误页(上游超时/重启窗口),
    // 生成很可能还活着——当断连处理, 落到 token 轮询取回。
    const err = await resp.json().catch(() => null);
    if (err && err.detail) throw new Error(err.detail);
    if (resp.status < 500) throw new Error(`HTTP ${resp.status}`);
    resp = null;   // 网关层 5xx → 走轮询
  }
  let data = null;
  if (resp) {
    try { data = await resp.json(); } catch { data = null; }
  }
  if (data && !data.pending) return data;
  data = await pollRoundResult(token);
  if (data.status === 'error') throw new Error(data.error || '生成失败');
  return data;
}

async function send(text, answers, echo) {
  if (sendBtn.disabled) return;
  if (pendingImageJob) await pendingImageJob;   // 选图后秒点发送: 等压缩完, 别把图弄丢
  const image = pendingImage;          // 先取走并清 chip: 图属于这一条消息
  setPendingImage(null);
  if (echo || image) addMsg(echo || '（参考图片）', 'user', image);
  sendBtn.disabled = true;
  overlay.classList.remove('hidden');
  overlayText.textContent = `${engineLabel.toUpperCase()} 正在推演结构…（建模与校验可能需要几分钟）`;
  const thinking = addMsg('…', 'status');
  if (!sessionId) sessionId = randomSid(); // 前端先定 session_id, 首轮即可轮询进度
  flowStartRound();

  try {
    const data = await requestRound('/api/chat',
      { session_id: sessionId, message: text, answers, image: image || undefined,
        mode_hint: outputMode !== 'auto' ? outputMode : undefined });
    sessionId = data.session_id;
    flowEndRound(data.phase);
    phasePill.textContent = PHASE_TEXT[data.phase] || data.phase;
    phasePill.className = `pill ${data.phase}`;
    const asking = data.phase === 'clarifying' || data.phase === 'plan_review';
    addMsg(data.reply || '(无回复)', asking ? 'agent question' : 'agent');
    renderSpec(data);
    if (asking) renderQuestions(data.questions);
    renderModelHistory(data.models || [], data.active_model_id);
    if (data.files && data.files.length) renderFiles(data.files);
  } catch (err) {
    flowEndRound('');
    addMsg(`出错了: ${err.message}`, 'agent question');
  } finally {
    thinking.remove();
    sendBtn.disabled = false;
    overlay.classList.add('hidden');
    overlay.classList.remove('live');
  }
}

form.addEventListener('submit', (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text && !pendingImage) return;   // 只发图不打字也允许
  input.value = '';
  send(text, [], text);
});

// ============ VSCode 式拖拽布局(宽度/高度记忆到 localStorage) ============
function bindDrag(handle, onMove, onEnd) {
  handle.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    handle.classList.add('dragging');
    document.body.classList.add('resizing');
    handle.setPointerCapture(e.pointerId);
    const move = (ev) => onMove(ev);
    const up = (ev) => {
      handle.classList.remove('dragging');
      document.body.classList.remove('resizing');
      handle.releasePointerCapture(ev.pointerId);
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', up);
      if (onEnd) onEnd();
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up);
  });
}

const sidePane = document.getElementById('side-pane');
const specCardEl = document.getElementById('spec-card');
const splitH = document.getElementById('split-h');

// 1. 竖向: 对话面板宽度
bindDrag(document.getElementById('split-v'), (e) => {
  const w = Math.min(window.innerWidth * 0.65, Math.max(300, window.innerWidth - e.clientX));
  sidePane.style.width = `${w}px`;
  resize(); // Three.js 画布跟随
}, () => {
  try { localStorage.setItem('t2c.sideW', sidePane.style.width); } catch { /* ignore */ }
});
try {
  const w = localStorage.getItem('t2c.sideW');
  if (w) sidePane.style.width = w;
} catch { /* ignore */ }

// 2. 横向: 参数卡高度(卡片出现后可拖)
bindDrag(splitH, (e) => {
  const top = sidePane.getBoundingClientRect().top;
  const h = Math.min(sidePane.clientHeight * 0.7, Math.max(90, e.clientY - top - 12));
  specCardEl.style.height = `${h}px`;
  specCardEl.style.maxHeight = 'none';
  specCardEl.style.flex = '0 0 auto';
}, () => {
  try { localStorage.setItem('t2c.specH', specCardEl.style.height); } catch { /* ignore */ }
});

// 3. 流程抽屉高度
// 抽屉现在是 viewer-pane 里的 flex 子项(停靠在底部), 所以拖拽要改 flex-basis:
// 直接设 height 会被 flex-basis 覆盖, 表现为"拖了没反应"。
// 高度也不再减 64 —— 旧版抽屉浮在 bottom:64 处, 现在它贴着底边。
const flowResize = document.getElementById('flow-resize');
bindDrag(flowResize, (e) => {
  const pane = document.getElementById('viewer-pane').getBoundingClientRect();
  const h = Math.min(pane.height * 0.7, Math.max(200, pane.bottom - e.clientY));
  flowDrawer.style.flexBasis = `${h}px`;
}, () => {
  try { localStorage.setItem('t2c.flowH', flowDrawer.style.flexBasis); } catch { /* ignore */ }
});
try {
  const h = localStorage.getItem('t2c.flowH');
  if (h && h.endsWith('px')) flowDrawer.style.flexBasis = h;
} catch { /* ignore */ }

// 开场示例: 直接发一句话, 后续问题由规划器现场生成。
function addExamples(items) {
  const row = document.createElement('div');
  row.className = 'chip-row';
  items.forEach((label) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = label;
    btn.addEventListener('click', () => {
      if (sendBtn.disabled) return;
      row.querySelectorAll('button').forEach((b) => { b.disabled = true; });
      btn.classList.add('chosen');
      sendText(label);
    });
    row.appendChild(btn);
  });
  messagesEl.appendChild(row);
}

addMsg('你好！描述任何你想要的三维物体，我会先问清楚关键选择，再给出方案并建模。', 'agent');
// 机械臂那条是实测跑通过的完整版: 笼统地说"我要个机械臂"会让规划器往
// 十几个零件的方向发散(实测必败), 把自由度和末端执行器说清楚才收敛得住。
addExamples([
  '我想要一个桌面台灯',
  '做一个直齿圆柱齿轮',
  '生成一个六角笔筒',
  '做一个可动的六自由度桌面机械臂：底座旋转、大臂俯仰、小臂俯仰、腕部俯仰与旋转，末端一个可开合的两指夹爪，总高约 400mm',
]);

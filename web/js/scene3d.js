// The 3D digital twin: floors, zones, static assets and live sensor nodes.
//
// Model coordinates are metres with the origin at the site's north-west corner;
// the scene is translated so the site centre sits at the world origin, which
// keeps orbit controls behaving predictably.

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

import { devicesForNode, nodeState, store } from './state.js';

const STATE_COLOR = {
  ok: 0x4ec98b,
  info: 0x45b8e0,
  warning: 0xe8b23c,
  critical: 0xef5f66,
  offline: 0x5b6675,
  unbound: 0x3a4453,
};

export class TwinScene {
  constructor(container, { onSelectNode } = {}) {
    this.container = container;
    this.onSelectNode = onSelectNode || (() => {});

    this.nodeMeshes = new Map();   // node id -> THREE.Mesh
    this.haloMeshes = new Map();   // node id -> THREE.Mesh (alert pulse)
    this.labels = new Map();       // node id -> HTMLElement
    this.floorGroups = new Map();  // floor id -> THREE.Group
    this.selectedNodeId = null;
    this.labelsVisible = true;
    this.disposables = [];

    this._initRenderer();
    this._initScene();
    this._initInteraction();

    this.clock = new THREE.Clock();
    this._animate = this._animate.bind(this);
    this.resize();
    this.renderer.setAnimationLoop(this._animate);

    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(container);
  }

  // --- setup ---------------------------------------------------------------

  _initRenderer() {
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.container.appendChild(this.renderer.domElement);

    this.labelLayer = document.createElement('div');
    this.labelLayer.style.cssText = 'position:absolute;inset:0;pointer-events:none;overflow:hidden;';
    this.container.appendChild(this.labelLayer);
  }

  _initScene() {
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x070a0e);
    this.scene.fog = new THREE.Fog(0x070a0e, 90, 220);

    this.camera = new THREE.PerspectiveCamera(48, 1, 0.1, 600);
    this.camera.position.set(46, 40, 56);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.maxPolarAngle = Math.PI * 0.49;
    this.controls.minDistance = 8;
    this.controls.maxDistance = 190;

    this.scene.add(new THREE.HemisphereLight(0x9fc6e0, 0x0a1018, 0.75));

    const key = new THREE.DirectionalLight(0xffffff, 1.15);
    key.position.set(38, 60, 26);
    key.castShadow = true;
    key.shadow.mapSize.set(2048, 2048);
    key.shadow.camera.near = 1;
    key.shadow.camera.far = 200;
    key.shadow.camera.left = -70;
    key.shadow.camera.right = 70;
    key.shadow.camera.top = 70;
    key.shadow.camera.bottom = -70;
    this.scene.add(key);

    const fill = new THREE.DirectionalLight(0x6fa8d0, 0.35);
    fill.position.set(-30, 25, -35);
    this.scene.add(fill);

    this.root = new THREE.Group();
    this.scene.add(this.root);
  }

  _initInteraction() {
    this.raycaster = new THREE.Raycaster();
    this.pointer = new THREE.Vector2();

    let downAt = null;
    this.renderer.domElement.addEventListener('pointerdown', (event) => {
      downAt = { x: event.clientX, y: event.clientY };
    });
    this.renderer.domElement.addEventListener('pointerup', (event) => {
      if (!downAt) return;
      const moved = Math.hypot(event.clientX - downAt.x, event.clientY - downAt.y);
      downAt = null;
      if (moved > 5) return; // it was an orbit drag, not a click
      this._pick(event);
    });
  }

  _pick(event) {
    const rect = this.renderer.domElement.getBoundingClientRect();
    this.pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    this.pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
    this.raycaster.setFromCamera(this.pointer, this.camera);

    const targets = [...this.nodeMeshes.values()].filter(
      (mesh) => mesh.visible && this._groupVisible(mesh),
    );
    const hits = this.raycaster.intersectObjects(targets, false);
    if (hits.length > 0) {
      this.onSelectNode(hits[0].object.userData.nodeId);
    }
  }

  // --- building ------------------------------------------------------------

  build(twin) {
    this._clearRoot();
    if (!twin) return;

    this.twin = twin;
    const [width, depth] = twin.site.size;
    this.offset = new THREE.Vector3(-width / 2, 0, -depth / 2);

    this._buildGround(width, depth);
    for (const floor of twin.floors) {
      const group = new THREE.Group();
      group.name = `floor:${floor.id}`;
      this.floorGroups.set(floor.id, group);
      this.root.add(group);
      this._buildSlab(group, floor, width, depth);
    }
    for (const zone of twin.zones) this._buildZone(zone);
    for (const asset of twin.assets) this._buildAsset(asset);
    for (const node of twin.nodes) this._buildNode(node);

    this.resetView();
  }

  _clearRoot() {
    for (const label of this.labels.values()) label.remove();
    this.labels.clear();
    this.nodeMeshes.clear();
    this.haloMeshes.clear();
    this.floorGroups.clear();

    while (this.root.children.length) {
      const child = this.root.children.pop();
      child.traverse?.((obj) => {
        obj.geometry?.dispose?.();
        if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose?.());
        else obj.material?.dispose?.();
      });
    }
  }

  _floorElevation(floorId) {
    const floor = this.twin?.floors.find((f) => f.id === floorId);
    return floor ? floor.elevation : 0;
  }

  _buildGround(width, depth) {
    const grid = new THREE.GridHelper(Math.max(width, depth) * 1.6, Math.round(Math.max(width, depth) * 1.6 / 2), 0x1c2735, 0x121a24);
    grid.position.y = -0.02;
    this.root.add(grid);

    const plane = new THREE.Mesh(
      new THREE.PlaneGeometry(Math.max(width, depth) * 2.2, Math.max(width, depth) * 2.2),
      new THREE.MeshStandardMaterial({ color: 0x0a0f15, roughness: 1, metalness: 0 }),
    );
    plane.rotation.x = -Math.PI / 2;
    plane.position.y = -0.05;
    plane.receiveShadow = true;
    this.root.add(plane);
  }

  _buildSlab(group, floor, width, depth) {
    const slab = new THREE.Mesh(
      new THREE.BoxGeometry(width, 0.25, depth),
      new THREE.MeshStandardMaterial({
        color: 0x131c26,
        roughness: 0.92,
        metalness: 0.05,
        transparent: floor.elevation > 0,
        opacity: floor.elevation > 0 ? 0.72 : 1,
      }),
    );
    slab.position.set(width / 2 + this.offset.x, floor.elevation, depth / 2 + this.offset.z);
    slab.receiveShadow = true;
    group.add(slab);

    const outline = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(width, 0.25, depth)),
      new THREE.LineBasicMaterial({ color: 0x2a3949 }),
    );
    outline.position.copy(slab.position);
    group.add(outline);
  }

  _buildZone(zone) {
    const group = this.floorGroups.get(zone.floor);
    if (!group) return;
    const [x, z, w, d] = zone.rect;
    const elevation = this._floorElevation(zone.floor);

    const pad = new THREE.Mesh(
      new THREE.PlaneGeometry(w, d),
      new THREE.MeshBasicMaterial({
        color: new THREE.Color(zone.color),
        transparent: true,
        opacity: 0.13,
        side: THREE.DoubleSide,
      }),
    );
    pad.rotation.x = -Math.PI / 2;
    pad.position.set(x + w / 2 + this.offset.x, elevation + 0.14, z + d / 2 + this.offset.z);
    pad.userData = { zoneId: zone.id };
    group.add(pad);

    const border = new THREE.LineLoop(
      new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(-w / 2, 0, -d / 2),
        new THREE.Vector3(w / 2, 0, -d / 2),
        new THREE.Vector3(w / 2, 0, d / 2),
        new THREE.Vector3(-w / 2, 0, d / 2),
      ]),
      new THREE.LineBasicMaterial({ color: new THREE.Color(zone.color), transparent: true, opacity: 0.55 }),
    );
    border.position.copy(pad.position);
    group.add(border);
  }

  _buildAsset(asset) {
    const group = this.floorGroups.get(asset.floor);
    if (!group) return;
    const [x, y, z] = asset.position;
    const [w, h, d] = asset.size;
    const elevation = this._floorElevation(asset.floor);

    const mesh = new THREE.Mesh(
      new THREE.BoxGeometry(w, h, d),
      new THREE.MeshStandardMaterial({
        color: new THREE.Color(asset.color),
        roughness: 0.62,
        metalness: 0.22,
        transparent: true,
        opacity: 0.9,
      }),
    );
    mesh.position.set(x + this.offset.x, elevation + y, z + this.offset.z);
    mesh.rotation.y = (asset.rotation || 0) * (Math.PI / 180);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    mesh.userData = { assetId: asset.id };
    group.add(mesh);

    const edges = new THREE.LineSegments(
      new THREE.EdgesGeometry(mesh.geometry),
      new THREE.LineBasicMaterial({ color: 0x8fb6cc, transparent: true, opacity: 0.22 }),
    );
    edges.position.copy(mesh.position);
    edges.rotation.copy(mesh.rotation);
    group.add(edges);
  }

  _buildNode(node) {
    const group = this.floorGroups.get(node.floor);
    if (!group) return;
    const [x, y, z] = node.position;
    const elevation = this._floorElevation(node.floor);
    const position = new THREE.Vector3(x + this.offset.x, elevation + y, z + this.offset.z);

    const mesh = new THREE.Mesh(
      new THREE.SphereGeometry(0.55, 24, 18),
      new THREE.MeshStandardMaterial({
        color: STATE_COLOR.offline,
        emissive: new THREE.Color(STATE_COLOR.offline),
        emissiveIntensity: 0.6,
        roughness: 0.35,
        metalness: 0.1,
      }),
    );
    mesh.position.copy(position);
    mesh.castShadow = true;
    mesh.userData = { nodeId: node.id };
    group.add(mesh);
    this.nodeMeshes.set(node.id, mesh);

    const halo = new THREE.Mesh(
      new THREE.RingGeometry(0.85, 1.15, 32),
      new THREE.MeshBasicMaterial({
        color: STATE_COLOR.critical,
        transparent: true,
        opacity: 0,
        side: THREE.DoubleSide,
      }),
    );
    halo.rotation.x = -Math.PI / 2;
    halo.position.set(position.x, elevation + 0.2, position.z);
    group.add(halo);
    this.haloMeshes.set(node.id, halo);

    // A thin stem makes the mounting height readable from any camera angle.
    const stem = new THREE.Mesh(
      new THREE.CylinderGeometry(0.05, 0.05, Math.max(0.1, y), 8),
      new THREE.MeshBasicMaterial({ color: 0x4a6274, transparent: true, opacity: 0.35 }),
    );
    stem.position.set(position.x, elevation + y / 2, position.z);
    group.add(stem);

    const label = document.createElement('div');
    label.className = 'node-label';
    label.textContent = node.name;
    label.dataset.state = 'offline';
    this.labelLayer.appendChild(label);
    this.labels.set(node.id, label);
  }

  // --- live updates --------------------------------------------------------

  refreshStates() {
    for (const [nodeId, mesh] of this.nodeMeshes) {
      const state = nodeState(nodeId);
      const color = STATE_COLOR[state] ?? STATE_COLOR.unbound;
      mesh.material.color.setHex(color);
      mesh.material.emissive.setHex(color);
      mesh.material.emissiveIntensity = state === 'offline' || state === 'unbound' ? 0.18 : 0.85;
      mesh.userData.state = state;

      const halo = this.haloMeshes.get(nodeId);
      if (halo) {
        const alerting = state === 'critical' || state === 'warning';
        halo.material.color.setHex(STATE_COLOR[state] ?? STATE_COLOR.warning);
        halo.userData.alerting = alerting;
        if (!alerting) halo.material.opacity = 0;
      }

      const label = this.labels.get(nodeId);
      if (label) {
        label.dataset.state = state;
        const devices = devicesForNode(nodeId);
        const primary = devices[0];
        const reading = primary ? store.latest.get(primary.device_id) : null;
        const headline = reading ? this._headline(reading) : '';
        const node = this.twin?.nodes.find((n) => n.id === nodeId);
        label.textContent = headline ? `${node ? node.name : nodeId} · ${headline}` : (node ? node.name : nodeId);
      }
    }
  }

  _headline(reading) {
    for (const metric of ['temp', 'co2', 'power_kw', 'vibration', 'humidity']) {
      if (reading[metric]) {
        const value = reading[metric].value;
        const unit = { temp: '°C', co2: 'ppm', power_kw: 'kW', humidity: '%' }[metric] || '';
        return `${Number(value).toFixed(metric === 'co2' ? 0 : 1)}${unit}`;
      }
    }
    const first = Object.values(reading)[0];
    return first ? String(first.value) : '';
  }

  setSelectedNode(nodeId) {
    this.selectedNodeId = nodeId;
    for (const [id, mesh] of this.nodeMeshes) {
      const scale = id === nodeId ? 1.55 : 1;
      mesh.scale.setScalar(scale);
    }
  }

  /** Pass a floor id to isolate that level, or `null` to show the whole site. */
  setActiveFloor(floorId) {
    for (const [id, group] of this.floorGroups) {
      group.visible = !floorId || id === floorId;
    }
    for (const [nodeId, label] of this.labels) {
      const mesh = this.nodeMeshes.get(nodeId);
      const visible = Boolean(mesh && mesh.visible && this._groupVisible(mesh));
      label.style.display = visible && this.labelsVisible ? '' : 'none';
    }
  }

  _groupVisible(mesh) {
    let parent = mesh.parent;
    while (parent) {
      if (parent.visible === false) return false;
      parent = parent.parent;
    }
    return true;
  }

  setLabelsVisible(visible) {
    this.labelsVisible = visible;
    for (const [nodeId, label] of this.labels) {
      const mesh = this.nodeMeshes.get(nodeId);
      label.style.display = visible && mesh?.visible ? '' : 'none';
    }
  }

  setAutoRotate(enabled) {
    this.controls.autoRotate = enabled;
    this.controls.autoRotateSpeed = 0.6;
  }

  resetView() {
    if (!this.twin) return;
    const [width, depth] = this.twin.site.size;
    const radius = Math.max(width, depth);
    this.camera.position.set(radius * 0.72, radius * 0.62, radius * 0.92);
    this.controls.target.set(0, 3, 0);
    this.controls.update();
  }

  focusNode(nodeId) {
    const mesh = this.nodeMeshes.get(nodeId);
    if (!mesh) return;
    const target = mesh.position.clone();
    this.controls.target.copy(target);
    const direction = this.camera.position.clone().sub(target).normalize();
    this.camera.position.copy(target.clone().add(direction.multiplyScalar(22)));
    this.controls.update();
  }

  /**
   * Match the drawing buffer to the container.
   *
   * Called every frame as well as from the ResizeObserver: observers do not
   * fire while the page is hidden, so a dashboard opened in a background tab
   * would otherwise stay stuck at the canvas default of 300x150.
   */
  resize() {
    const width = this.container.clientWidth;
    const height = this.container.clientHeight;
    if (width === 0 || height === 0) return false;

    const ratio = Math.min(window.devicePixelRatio, 2);
    const canvas = this.renderer.domElement;
    if (canvas.width === Math.round(width * ratio) && canvas.height === Math.round(height * ratio)) {
      return false;
    }
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    return true;
  }

  _animate() {
    this.resize();
    const elapsed = this.clock.getElapsedTime();
    this.controls.update();

    for (const halo of this.haloMeshes.values()) {
      if (!halo.userData.alerting) continue;
      const pulse = (Math.sin(elapsed * 3.2) + 1) / 2;
      halo.material.opacity = 0.18 + pulse * 0.42;
      halo.scale.setScalar(1 + pulse * 0.35);
    }

    this._positionLabels();
    this.renderer.render(this.scene, this.camera);
  }

  _positionLabels() {
    if (!this.labelsVisible) return;
    const width = this.container.clientWidth;
    const height = this.container.clientHeight;
    const projected = new THREE.Vector3();

    for (const [nodeId, label] of this.labels) {
      const mesh = this.nodeMeshes.get(nodeId);
      if (!mesh || !mesh.visible || !this._groupVisible(mesh)) {
        label.style.display = 'none';
        continue;
      }
      projected.copy(mesh.position).project(this.camera);
      if (projected.z > 1) {
        label.style.display = 'none';
        continue;
      }
      label.style.display = '';
      label.style.left = `${((projected.x + 1) / 2) * width}px`;
      label.style.top = `${((-projected.y + 1) / 2) * height}px`;
    }
  }

  dispose() {
    this.renderer.setAnimationLoop(null);
    this.resizeObserver.disconnect();
    this._clearRoot();
    this.renderer.dispose();
  }
}

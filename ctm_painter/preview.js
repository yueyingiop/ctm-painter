"use strict";

document.getElementById("id").textContent = PROJECT.id;

function showError(message) {
  const element = document.getElementById("error");
  element.textContent = message;
  element.style.display = "block";
}

window.addEventListener("error", event => showError(event.message));

async function start() {
  const renderer = new THREE.WebGLRenderer({
    antialias: true,
    alpha: false,
    preserveDrawingBuffer: true
  });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.setSize(innerWidth, innerHeight);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  document.body.prepend(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x171e24);
  const camera = new THREE.PerspectiveCamera(45, innerWidth / innerHeight, 0.1, 500);
  const target = new THREE.Vector3(0, 1.5, 0);
  let renderRequested = false;
  let azimuth = 0.68;
  let elevation = 0.45;
  let distance = 14;

  function requestRender() {
    if (renderRequested) {
      return;
    }
    renderRequested = true;
    requestAnimationFrame(() => {
      renderRequested = false;
      renderer.render(scene, camera);
    });
  }

  function updateCamera() {
    camera.position.set(
      target.x + distance * Math.cos(elevation) * Math.sin(azimuth),
      target.y + distance * Math.sin(elevation),
      target.z + distance * Math.cos(elevation) * Math.cos(azimuth)
    );
    camera.lookAt(target);
    requestRender();
  }

  updateCamera();
  scene.add(new THREE.AmbientLight(0xffffff, 1.9));
  const sunlight = new THREE.DirectionalLight(0xfff5de, 2.4);
  sunlight.position.set(8, 16, 10);
  scene.add(sunlight);

  const grid = new THREE.GridHelper(64, 64, 0x536570, 0x2c3a43);
  scene.add(grid);
  const ground = new THREE.Mesh(
    new THREE.PlaneGeometry(64, 64),
    new THREE.MeshBasicMaterial({ visible: false })
  );
  ground.rotation.x = -Math.PI / 2;
  scene.add(ground);

  const textureLoader = new THREE.TextureLoader();
  const textures = {};
  const litMaterials = {};
  const unlitMaterials = {};
  const renderTypeSelect = document.getElementById("render-type");
  const blockTypes = PROJECT.blocks || [PROJECT];
  const blockSelect = document.getElementById("block-type");
  let selectedType = 0;
  const renderTypes = blockTypes.map(block => block.renderType || "cutout");
  const textureKey = (type, key) => type + "/" + key;
  renderTypeSelect.value = renderTypes[0];
  document.getElementById("block-choice").hidden = blockTypes.length < 2;
  blockTypes.forEach((block, type) => {
    const text = block.name === block.id.split(":").pop() ? block.id : block.name + " · " + block.id;
    blockSelect.add(new Option(text, type));
  });
  blockSelect.onchange = () => {
    selectedType = Number(blockSelect.value);
    renderTypeSelect.value = renderTypes[selectedType];
  };

  await Promise.all(blockTypes.flatMap((block, type) => Object.entries(block.textures).map(async ([key, url]) => {
    const mask = textureKey(type, key);
    const texture = await textureLoader.loadAsync(url);
    texture.magFilter = THREE.NearestFilter;
    texture.minFilter = THREE.NearestFilter;
    texture.generateMipmaps = false;
    texture.colorSpace = THREE.SRGBColorSpace;
    textures[mask] = texture;
    const options = {
      map: texture,
      side: THREE.DoubleSide,
      forceSinglePass: true,
      transparent: renderTypes[type] === "translucent",
      depthWrite: renderTypes[type] !== "translucent",
      alphaTest: renderTypes[type] === "cutout" ? 0.1 : 0
    };
    litMaterials[mask] = new THREE.MeshLambertMaterial(options);
    unlitMaterials[mask] = new THREE.MeshBasicMaterial(options);
  })));

  const animations = await Promise.all(blockTypes.flatMap((block, type) => Object.entries(block.animations || {}).map(async ([key, data]) => {
    const mask = textureKey(type, key);
    const frames = [textures[mask]];
    frames.push(...await Promise.all(data.frames.map(async url => {
      const frame = await textureLoader.loadAsync(url);
      frame.colorSpace = textures[mask].colorSpace;
      frame.magFilter = textures[mask].magFilter;
      frame.minFilter = textures[mask].minFilter;
      frame.generateMipmaps = false;
      return frame;
    })));
    let duration = 0;
    const ends = data.timeline.map(([, ticks]) => (duration += ticks));
    return {mask, frames, timeline: data.timeline, ends, duration};
  })));
  if (animations.length) {
    const start = performance.now();
    setInterval(() => {
      const elapsed = Math.floor((performance.now() - start) / 50);
      let changed = false;
      for (const data of animations) {
        const tick = elapsed % data.duration;
        let low = 0, high = data.ends.length - 1;
        while (low < high) {
          const middle = Math.floor((low + high) / 2);
          if (tick < data.ends[middle]) high = middle;
          else low = middle + 1;
        }
        const frame = data.frames[data.timeline[low][0]];
        const lit = litMaterials[data.mask];
        if (lit.map !== frame) {
          lit.map = frame;
          unlitMaterials[data.mask].map = frame;
          changed = true;
        }
      }
      if (changed) requestRender();
    }, 50);
  }

  // Preserve the texture axes of the cube model on each separate face.
  const faceNormals = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]];
  // Each face uses a texture-local north vector followed by an east vector.
  const faceNames = ["east", "west", "up", "down", "south", "north"];
  const faceAxes = [
    [[0, 1, 0], [0, 0, -1]],
    [[0, 1, 0], [0, 0, 1]],
    [[0, 0, -1], [1, 0, 0]],
    [[0, 0, 1], [1, 0, 0]],
    [[0, 1, 0], [1, 0, 0]],
    [[0, 1, 0], [-1, 0, 0]]
  ];
  // Separate face meshes are sorted by their own centers for alpha blending.
  const faceGeometries = faceAxes.map(([north, east], face) => {
    const basis = new THREE.Matrix4().makeBasis(new THREE.Vector3(...east), new THREE.Vector3(...north),
                                              new THREE.Vector3(...faceNormals[face]));
    return new THREE.PlaneGeometry(1, 1).applyMatrix4(basis);
  });
  const neighborOffsets = [
    [0, 1], [1, 0], [0, -1], [-1, 0],
    [1, 1], [1, -1], [-1, -1], [-1, 1]
  ];
  const blocks = new Map();
  const history = [];
  let tool = "place";
  let useLighting = true;

  function cellKey(x, y, z) {
    return `${x},${y},${z}`;
  }

  function sameBlockAt(x, y, z, type) {
    return blocks.get(cellKey(x, y, z))?.userData.type === type;
  }

  function materialFor(x, y, z, face, type) {
    const block = blockTypes[type];
    const group = block.faceGroups[faceNames[face]];
    const spatialBlocking = block.spatialBlocking?.[group] === true;
    const [north, east] = faceAxes[face];
    const normal = faceNormals[face];
    let rawMask = 0;
    let blockedMask = 0;
    neighborOffsets.forEach(([u, v], index) => {
      const nx = x + u * east[0] + v * north[0];
      const ny = y + u * east[1] + v * north[1];
      const nz = z + u * east[2] + v * north[2];
      if (!sameBlockAt(nx, ny, nz, type)) return;
      if (spatialBlocking && sameBlockAt(nx + normal[0], ny + normal[1], nz + normal[2], type)) {
        blockedMask |= 1 << index;
      } else {
        rawMask |= 1 << index;
      }
    });
    // A hidden primary face also interrupts its two adjacent corner connections.
    for (let corner = 0; corner < 4; corner++) {
      const edges = (1 << corner) | (1 << ((corner + 1) % 4));
      if (blockedMask & edges) rawMask &= ~(1 << (corner + 4));
    }
    const materials = useLighting ? litMaterials : unlitMaterials;
    return materials[textureKey(type, group + ":" + block.lookup[rawMask])];
  }

  function refresh() {
    for (const block of blocks.values()) {
      const [x, y, z] = block.userData.cell;
      const type = block.userData.type;
      faceNormals.forEach(([dx, dy, dz], face) => {
        const mesh = block.children.find(child => child.userData.face === face);
        if (sameBlockAt(x + dx, y + dy, z + dz, type)) {
          if (mesh) block.remove(mesh);
          return;
        }
        const material = materialFor(x, y, z, face, type);
        if (mesh) {
          mesh.material = material;
        } else {
          const surface = new THREE.Mesh(faceGeometries[face], material);
          surface.position.set(dx / 2, dy / 2, dz / 2);
          surface.userData.face = face;
          block.add(surface);
        }
      });
    }
    document.getElementById("status").textContent =
      `${blocks.size} 个方块 · ${Object.keys(textures).length} 种纹理 · ` +
      (PROJECT.blocks ? `${blockTypes.length} 种方块` : PROJECT.applicationMode) +
      (PROJECT.mode === "create" ? " · 机械动力 CTM" : "");
    document.getElementById("undo").disabled = history.length === 0;
    requestRender();
  }

  function add(x, y, z, type = selectedType) {
    if (blocks.has(cellKey(x, y, z))) {
      return;
    }
    const block = new THREE.Group();
    block.position.set(x + 0.5, y + 0.5, z + 0.5);
    block.userData.cell = [x, y, z];
    block.userData.type = type;
    blocks.set(cellKey(x, y, z), block);
    scene.add(block);
  }

  function remove(x, y, z) {
    const key = cellKey(x, y, z);
    const mesh = blocks.get(key);
    if (mesh) {
      scene.remove(mesh);
      blocks.delete(key);
    }
  }

  function snapshot() {
    history.push([...blocks.values()].map(mesh => [...mesh.userData.cell, mesh.userData.type]));
    if (history.length > 100) {
      history.shift();
    }
  }

  function empty() {
    for (const mesh of blocks.values()) {
      scene.remove(mesh);
    }
    blocks.clear();
  }

  function preset(name) {
    snapshot();
    empty();
    if (name === "wall") {
      for (let x = -2; x < 3; x++) {
        for (let y = 0; y < 4; y++) {
          if (x !== 0 || y !== 2) {
            add(x, y, 0);
          }
        }
      }
    }
    if (name === "floor") {
      for (let x = -2; x < 3; x++) {
        for (let z = -2; z < 3; z++) {
          if (x !== 0 || z !== 0) {
            add(x, 0, z);
          }
        }
      }
    }
    if (name === "corner") {
      for (let y = 0; y < 3; y++) {
        for (let index = 0; index < 4; index++) {
          add(index, y, 0);
          add(0, y, index);
        }
      }
    }
    refresh();
  }

  for (const name of ["wall", "floor", "corner"]) {
    document.getElementById(name).onclick = () => preset(name);
  }

  document.getElementById("clear").onclick = () => {
    snapshot();
    empty();
    refresh();
  };

  document.getElementById("undo").onclick = () => {
    if (!history.length) {
      return;
    }
    const previous = history.pop();
    empty();
    for (const cell of previous) {
      add(...cell);
    }
    refresh();
  };

  for (const name of ["place", "remove"]) {
    document.getElementById(name).onclick = () => {
      tool = name;
      for (const other of ["place", "remove"]) {
        document.getElementById(other).classList.toggle("active", other === tool);
      }
    };
  }

  document.getElementById("grid").onchange = event => {
    grid.visible = event.target.checked;
    requestRender();
  };
  document.getElementById("lighting").onchange = event => {
    useLighting = event.target.checked;
    refresh();
  };
  renderTypeSelect.onchange = () => {
    renderTypes[selectedType] = renderTypeSelect.value;
    for (const key of Object.keys(blockTypes[selectedType].textures)) {
      const id = textureKey(selectedType, key);
      for (const material of [litMaterials[id], unlitMaterials[id]]) {
        material.transparent = renderTypeSelect.value === "translucent";
        material.depthWrite = !material.transparent;
        material.alphaTest = renderTypeSelect.value === "cutout" ? 0.1 : 0;
        material.needsUpdate = true;
      }
    }
    requestRender();
  };
  document.getElementById("reset").onclick = () => {
    target.set(0, 1.5, 0);
    azimuth = 0.68;
    elevation = 0.45;
    distance = 14;
    updateCamera();
  };
  document.getElementById("screenshot").onclick = () => {
    renderer.render(scene, camera);
    const link = document.createElement("a");
    link.download = "connected-texture-preview.png";
    link.href = renderer.domElement.toDataURL("image/png");
    link.click();
  };

  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  const canvas = renderer.domElement;
  let gesture = null;

  canvas.addEventListener("contextmenu", event => event.preventDefault());
  canvas.addEventListener("pointerdown", event => {
    gesture = {
      x: event.clientX,
      y: event.clientY,
      lastX: event.clientX,
      lastY: event.clientY,
      button: event.button,
      moved: false
    };
    canvas.setPointerCapture(event.pointerId);
  });

  canvas.addEventListener("pointermove", event => {
    if (!gesture) {
      return;
    }
    const dx = event.clientX - gesture.lastX;
    const dy = event.clientY - gesture.lastY;
    if (Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y) > 4) {
      gesture.moved = true;
    }
    if (gesture.button === 2) {
      azimuth -= dx * 0.008;
      elevation = THREE.MathUtils.clamp(elevation + dy * 0.008, -1.35, 1.45);
    }
    if (gesture.button === 1) {
      const right = new THREE.Vector3().setFromMatrixColumn(camera.matrixWorld, 0);
      const up = new THREE.Vector3().setFromMatrixColumn(camera.matrixWorld, 1);
      target.addScaledVector(right, -dx * distance * 0.0015);
      target.addScaledVector(up, dy * distance * 0.0015);
    }
    gesture.lastX = event.clientX;
    gesture.lastY = event.clientY;
    updateCamera();
  });

  canvas.addEventListener("pointerup", event => {
    if (!gesture) {
      return;
    }
    const isClick = gesture.button === 0 && !gesture.moved;
    gesture = null;
    if (!isClick) {
      return;
    }
    pointer.set(event.clientX / innerWidth * 2 - 1, 1 - event.clientY / innerHeight * 2);
    camera.updateMatrixWorld();
    scene.updateMatrixWorld(true);
    raycaster.setFromCamera(pointer, camera);
    const hit = raycaster.intersectObjects([...blocks.values(), ground], true)[0];
    if (!hit) {
      return;
    }
    if (tool === "remove" || event.shiftKey) {
      if (hit.object === ground) {
        return;
      }
      snapshot();
      remove(...hit.object.parent.userData.cell);
    } else {
      const normal = hit.face.normal.clone().transformDirection(hit.object.matrixWorld);
      const point = hit.point.clone().addScaledVector(normal, 0.005);
      const cell = [Math.floor(point.x), Math.floor(point.y), Math.floor(point.z)];
      if (blocks.has(cellKey(...cell))) {
        return;
      }
      snapshot();
      add(...cell);
    }
    refresh();
  });

  canvas.addEventListener("pointercancel", () => { gesture = null; });
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    distance = THREE.MathUtils.clamp(distance * Math.exp(event.deltaY * 0.001), 2, 100);
    updateCamera();
  }, { passive: false });

  window.addEventListener("resize", () => {
    camera.aspect = innerWidth / innerHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(innerWidth, innerHeight);
    requestRender();
  });

  if (blockTypes.length === 1) {
    preset("wall");
  } else {
    blockTypes.forEach((_, type) => {
      const x = (type % 4) * 2 - Math.min(blockTypes.length, 4);
      const z = Math.floor(type / 4) * 2;
      add(x, 0, z, type);
      add(x + 1, 0, z, type);
    });
  }
  history.length = 0;
  refresh();
  requestRender();
}

start().catch(error => {
  showError("预览载入失败，请使用支持 WebGL 的浏览器打开此文件。" + error.message);
});

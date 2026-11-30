"""Exercise the exported single-file preview through Chromium DevTools."""
from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websocket

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
from PIL import Image
from ctm_painter.exporter import combined_preview_html, preview_html
from ctm_painter.project import APPLICATION_MODES, FACES, PaintLayer, Project, atomic_write
sys.stdout.reconfigure(encoding="utf-8")
browser = next((p for p in [Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
                          Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")] if p.exists()), None)
if browser is None:
    raise SystemExit("Chromium browser not found")
preview = root / "验证" / "preview.html"
if not preview.exists():
    raise SystemExit("Run tools/make_demo.py first")

errors = []
with tempfile.TemporaryDirectory(prefix="ctm-browser-") as profile:
    process = subprocess.Popen([str(browser), "--headless=new", "--no-first-run", "--no-default-browser-check",
                                "--remote-debugging-port=0", "--remote-allow-origins=*",
                                "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                "--window-size=1400,900", "--user-data-dir=" + profile, preview.as_uri()],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    socket = None
    try:
        port_file = Path(profile) / "DevToolsActivePort"
        deadline = time.monotonic() + 25
        while not port_file.exists() and time.monotonic() < deadline:
            time.sleep(.1)
        if not port_file.exists():
            raise RuntimeError("Browser debugger startup timed out")
        port = port_file.read_text().splitlines()[0]
        tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list"))
        page = next(tab for tab in tabs if tab.get("type") == "page")
        socket = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=15, suppress_origin=True)
        sequence = 0

        def command(method: str, params: dict | None = None):
            global sequence
            sequence += 1
            socket.send(json.dumps({"id": sequence, "method": method, "params": params or {}}))
            while True:
                result = json.loads(socket.recv())
                if result.get("method") == "Runtime.exceptionThrown":
                    errors.append(result["params"])
                if result.get("id") == sequence:
                    if "error" in result:
                        raise RuntimeError(result["error"])
                    return result.get("result", {})

        def evaluate(expression):
            result = command("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
            if "exceptionDetails" in result:
                raise RuntimeError(result["exceptionDetails"])
            return result.get("result", {}).get("value")

        command("Runtime.enable")
        command("Page.enable")
        command("Network.enable")
        command("Network.emulateNetworkConditions", {"offline": True, "latency": 0,
                                                       "downloadThroughput": 0, "uploadThroughput": 0})
        command("Emulation.setDeviceMetricsOverride", {"width": 1400, "height": 900,
                                                        "deviceScaleFactor": 1, "mobile": False})
        command("Page.reload", {"ignoreCache": True})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = evaluate("document.getElementById('status')?.textContent || ''")
            if "个方块" in str(status):
                break
            time.sleep(.2)
        else:
            raise RuntimeError("Preview did not finish loading: " + str(status))
        assert status.startswith("19 "), status
        assert evaluate("Object.keys(PROJECT.textures).length") == 165
        for name, expected in (("floor", 24), ("corner", 21), ("clear", 0), ("undo", 21), ("clear", 0)):
            evaluate(f"document.getElementById('{name}').click()")
            actual = evaluate("document.getElementById('status').textContent")
            assert actual.startswith(str(expected) + " "), (name, actual)
        for event in ("mousePressed", "mouseReleased"):
            command("Input.dispatchMouseEvent", {"type": event, "x": 900, "y": 600,
                                                  "button": "left", "clickCount": 1})
        status = evaluate("document.getElementById('status').textContent")
        assert status.startswith("1 "), ("Manual ground placement", status)
        evaluate("document.getElementById('remove').click()")
        for event in ("mousePressed", "mouseReleased"):
            command("Input.dispatchMouseEvent", {"type": event, "x": 900, "y": 600,
                                                  "button": "left", "clickCount": 1})
        status = evaluate("document.getElementById('status').textContent")
        assert status.startswith("0 "), ("Manual removal", status)
        evaluate("document.getElementById('undo').click()")
        assert evaluate("document.getElementById('status').textContent").startswith("1 ")
        evaluate("document.getElementById('place').click()")
        for render_type in ("translucent", "solid", "cutout"):
            evaluate(f"document.getElementById('render-type').value='{render_type}'; document.getElementById('render-type').dispatchEvent(new Event('change'))")
        evaluate("document.getElementById('wall').click()")
        evaluate("document.getElementById('lighting').click()")
        evaluate("document.getElementById('grid').click()")
        time.sleep(.4)
        result = command("Page.captureScreenshot", {"format": "png"})
        (root / "验证" / "三维预览验证.png").write_bytes(base64.b64decode(result["data"]))
        error_text = evaluate("document.getElementById('error').textContent")
        assert not error_text, error_text
        assert not errors, errors
        # Check every contact in the wall, floor and corner, including the depth axis.
        checked_faces = evaluate("""(() => {
          const original = THREE.Scene.prototype.add;
          let scene;
          THREE.Scene.prototype.add = function(...objects) {
            scene = this;
            return original.apply(this, objects);
          };
          const normals = [[1,0,0],[-1,0,0],[0,1,0],[0,-1,0],[0,0,1],[0,0,-1]];
          const mode = document.getElementById('render-type');
          mode.value = 'translucent';
          mode.dispatchEvent(new Event('change'));
          let hidden = 0;
          for (const preset of ['wall', 'floor', 'corner']) {
            document.getElementById(preset).click();
            const meshes = scene.children.filter(mesh => mesh.userData.cell);
            const cells = new Set(meshes.map(mesh => mesh.userData.cell.join(',')));
            for (const mesh of meshes) {
              const faces = new Map(mesh.children.map(child => [child.userData.face, child.material]));
              for (const [face, normal] of normals.entries()) {
                const neighbor = mesh.userData.cell.map((value, axis) => value + normal[axis]);
                const covered = cells.has(neighbor.join(','));
                if (faces.has(face) === covered) return -1;
                const material = faces.get(face);
                if (material && (!material.transparent || material.side !== THREE.DoubleSide || material.depthWrite)) return -1;
                if (covered) hidden++;
              }
            }
          }
          window.testScene = scene;
          return hidden;
        })()""")
        assert checked_faces > 0, checked_faces
        # Remove a corner block through the canvas and verify both incident faces return on its neighbors.
        screen = evaluate("""(() => {
          const target = new THREE.Vector3(0, 1.5, 0);
          const camera = new THREE.PerspectiveCamera(45, innerWidth / innerHeight, .1, 500);
          camera.position.copy(target).add(new THREE.Vector3(
            14 * Math.cos(.45) * Math.sin(.68), 14 * Math.sin(.45), 14 * Math.cos(.45) * Math.cos(.68)));
          camera.lookAt(target);
          camera.updateMatrixWorld();
          const ndc = new THREE.Vector3(.5, 3, .5).project(camera);
          return {x: (1 + ndc.x) * innerWidth / 2, y: (1 - ndc.y) * innerHeight / 2};
        })()""")
        for event in ("mousePressed", "mouseReleased"):
            command("Input.dispatchMouseEvent", {"type": event, **screen, "button": "left", "clickCount": 1,
                                                  "modifiers": 8})
        assert evaluate("document.getElementById('status').textContent").startswith("20 ")
        exposed_faces = """(() => {
            const cubes = window.testScene.children.filter(mesh => mesh.userData.cell);
            return [[1,2,0,1], [0,1,0,2], [0,2,1,5]].map(([x,y,z,face]) => {
              const mesh = cubes.find(cube => cube.userData.cell.join(',') === [x,y,z].join(','));
              return mesh.children.some(surface => surface.userData.face === face);
            });
        })()"""
        assert evaluate(exposed_faces) == [True, True, True]
        evaluate("document.getElementById('undo').click()")
        assert evaluate(exposed_faces) == [False, False, False]
        glass = Project(4, "four", "detail")
        glass.set_application_mode("individual")
        for face, color in (("north", (255, 0, 0, 192)), ("south", (0, 0, 255, 128)), ("down", (0, 255, 0, 255))):
            group = glass.add_group(face)
            glass.assign_group(face, group)
            for mask in glass.rules.by_mask:
                glass.groups[group].stacks[str(mask)][0].image = Image.new("RGBA", (4, 4), color)
        glass_preview = root / "验证" / "半透明双面验证.html"
        atomic_write(glass_preview, preview_html(glass, render_type="translucent").encode("utf-8"))
        command("Page.navigate", {"url": glass_preview.as_uri()})
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if evaluate("document.getElementById('status')?.textContent || ''").startswith("19 "):
                break
            time.sleep(.1)
        else:
            raise RuntimeError("Glass preview did not load")
        evaluate("document.getElementById('lighting').click(); document.getElementById('grid').click()")

        def preview_pixel(point, elevation=.45):
            screen = evaluate(f"""(() => {{
                const elevation = {elevation};
                const target = new THREE.Vector3(0, 1.5, 0);
                const camera = new THREE.PerspectiveCamera(45, innerWidth / innerHeight, .1, 500);
                camera.position.copy(target).add(new THREE.Vector3(
                    14 * Math.cos(elevation) * Math.sin(.68), 14 * Math.sin(elevation),
                    14 * Math.cos(elevation) * Math.cos(.68)));
                camera.lookAt(target);
                camera.updateMatrixWorld();
                const ndc = new THREE.Vector3(...{json.dumps(point)}).project(camera);
                return [Math.round((1 + ndc.x) * innerWidth / 2), Math.round((1 - ndc.y) * innerHeight / 2)];
            }})()""")
            time.sleep(.15)
            screenshot = command("Page.captureScreenshot", {"format": "png"})
            with Image.open(io.BytesIO(base64.b64decode(screenshot["data"]))) as shot:
                return shot.getpixel(tuple(screen))[:3]

        # The far red face must contribute through the near blue face in WebGL.
        through_glass = preview_pixel([.5, 1.36, .5])
        red, green, blue = through_glass
        assert blue > red > 60 and green < 30, through_glass
        for event, y in (("mousePressed", 500), ("mouseMoved", 345), ("mouseReleased", 345)):
            command("Input.dispatchMouseEvent", {"type": event, "x": 900, "y": y,
                                                  "button": "right", "buttons": 0 if event == "mouseReleased" else 2,
                                                  "clickCount": 1})
        bottom = preview_pixel([.5, 0, .5], .45 - 155 * .008)
        assert bottom[1] > 230 and bottom[0] < 25 and bottom[2] < 25, bottom
        group_checks = []
        preview_cases = [(mode, "detail") for mode in APPLICATION_MODES] + [("individual", "create")]
        for mode, draw_mode in preview_cases:
            project = Project(4, "four", draw_mode)
            project.set_application_mode(mode)
            if mode == "top_sides":
                side = project.add_group("侧面")
                project.assign_group("north", side)
            elif mode == "individual":
                for face in list(FACES)[1:]:
                    group = project.add_group(face)
                    project.assign_group(face, group)
            colors = ["red", "blue", "lime", "yellow", "magenta", "cyan"]
            for index, group in enumerate(project.groups.values()):
                for key, stack in group.stacks.items():
                    color = (int(key), 31 * index, 200, 255) if draw_mode == "create" and key != "base" else colors[index]
                    stack[0].image = Image.new("RGBA", (4, 4), color)
            filename = "机械动力CTM三维预览.html" if draw_mode == "create" else f"纹理组预览-{mode}.html"
            group_preview = root / "验证" / filename
            atomic_write(group_preview, preview_html(project).encode("utf-8"))
            command("Page.navigate", {"url": group_preview.as_uri()})
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                if evaluate("document.getElementById('status')?.textContent || ''").startswith("19 "):
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("Grouped preview did not load")
            evaluate("""(() => {
              const original = THREE.Scene.prototype.add;
              THREE.Scene.prototype.add = function(...objects) {
                window.testScene = this;
                return original.apply(this, objects);
              };
              document.getElementById('wall').click();
              document.getElementById('lighting').click();
            })()""")
            time.sleep(.15)
            materials_match = evaluate("""(() => {
              const faces = ['east', 'west', 'up', 'down', 'south', 'north'];
              const axes = [[[0,1,0],[0,0,-1]], [[0,1,0],[0,0,1]], [[0,0,-1],[1,0,0]],
                            [[0,0,1],[1,0,0]], [[0,1,0],[1,0,0]], [[0,1,0],[-1,0,0]]];
              const offsets = [[0,1],[1,0],[0,-1],[-1,0],[1,1],[1,-1],[-1,-1],[-1,1]];
              const meshes = window.testScene.children.filter(mesh => mesh.userData.cell);
              const cells = new Set(meshes.map(mesh => mesh.userData.cell.join(',')));
              return meshes.length === 19 && meshes.every(mesh => faces.every((face, index) => {
                const surface = mesh.children.find(child => child.userData.face === index);
                if (!surface) return true;
                const [north, east] = axes[index];
                let mask = 0;
                offsets.forEach(([u, v], bit) => {
                  const cell = mesh.userData.cell.map((value, axis) => value + u * east[axis] + v * north[axis]);
                  if (cells.has(cell.join(','))) mask |= 1 << bit;
                });
                const expected = PROJECT.textures[PROJECT.faceGroups[face] + ':' + PROJECT.lookup[mask]];
                return surface.material.map.image.src === expected;
              }));
            })()""")
            assert materials_match, mode
            assert evaluate("document.getElementById('error').textContent") == ""
            if draw_mode == "create":
                assert evaluate("Object.keys(PROJECT.textures).length") == 47 * 6
                assert evaluate("PROJECT.lookup[16] === 0 && PROJECT.lookup[19] === 19 && PROJECT.lookup[255] === 255")
                assert "机械动力 CTM" in evaluate("document.getElementById('status').textContent")
            elif mode == "individual":
                screenshot = command("Page.captureScreenshot", {"format": "png"})
                (root / "验证" / "六面独立三维预览验证.png").write_bytes(base64.b64decode(screenshot["data"]))
            if draw_mode == "detail":
                group_checks.append(APPLICATION_MODES[mode])
        project = Project(4, "four", "detail")
        project.stacks["0"] = [
            PaintLayer("Red", Image.new("RGBA", (4, 4), "red"), animated=True, ticks=5),
            PaintLayer("Blue", Image.new("RGBA", (4, 4), "blue"), animated=True, ticks=15),
        ]
        project.selected_layers["0"] = project.stacks["0"][0].uid
        animation_preview = root / "验证" / "动态纹理三维预览.html"
        atomic_write(animation_preview, preview_html(project).encode("utf-8"))
        command("Page.navigate", {"url": animation_preview.as_uri()})
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if evaluate("document.getElementById('status')?.textContent || ''").startswith("19 "):
                break
            time.sleep(.1)
        else:
            raise RuntimeError("Animation preview did not load")
        assert evaluate("""(() => {
            const key = PROJECT.faceGroups.up + ':0';
            if (JSON.stringify(PROJECT.animations[key].timeline) !== '[[0,5],[1,15]]') return false;
            const original = THREE.Scene.prototype.add;
            THREE.Scene.prototype.add = function(...objects) {
                window.testScene = this;
                return original.apply(this, objects);
            };
            document.getElementById('clear').click();
            return true;
        })()""")
        for event in ("mousePressed", "mouseReleased"):
            command("Input.dispatchMouseEvent", {"type": event, "x": 900, "y": 600,
                                                  "button": "left", "clickCount": 1})
        assert evaluate("document.getElementById('status').textContent").startswith("1 ")
        assert evaluate("""new Promise(resolve => {
            const key = PROJECT.faceGroups.up + ':0';
            const observed = new Set();
            const deadline = performance.now() + 2500;
            const timer = setInterval(() => {
                const mesh = window.testScene?.children.find(object => object.userData.cell);
                const top = mesh?.children.find(child => child.userData.face === 2);
                if (top) observed.add(top.material.map.image.src);
                const seenBoth = observed.has(PROJECT.textures[key]) &&
                                 observed.has(PROJECT.animations[key].frames[0]);
                if (seenBoth || performance.now() > deadline) {
                    clearInterval(timer);
                    resolve(seenBoth);
                }
            }, 25);
        })""")
        blocks = [Project(4, "four", "detail", namespace="examplemod", block_id=block_id)
                  for block_id in ("a_block", "b_block")]
        # Reuse group IDs deliberately to verify that texture keys are local to each block.
        blocks[1].groups = blocks[0].groups.copy()
        group = blocks[0].active_group
        blocks[1].groups[group] = blocks[0].current_group.copy("方块 B", "group_1")
        blocks[1].groups[group].uid = group
        blocks[1].active_group = group
        blocks[1].face_groups = dict.fromkeys(FACES, group)
        for i, project in enumerate(blocks):
            for pattern in project.rules.patterns:
                project.layers[pattern.mask] = Image.new("RGBA", (4, 4), (20 + pattern.mask * 12, 80 + 140 * i, 30, 255))
        collection = root / "验证" / "多项目联合预览.html"
        atomic_write(collection, combined_preview_html(blocks).encode("utf-8"))
        command("Page.navigate", {"url": collection.as_uri()})
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if evaluate("document.getElementById('status')?.textContent || ''").startswith("4 "):
                break
            time.sleep(.1)
        else:
            raise RuntimeError("Joint preview did not load")
        # Capture the existing scene through a repaint, leaving the mixed layout in place.
        assert evaluate("""(() => {
            const add = THREE.Scene.prototype.add;
            const select = document.getElementById('block-type');
            THREE.Scene.prototype.add = function(...objects) {
                window.testScene = this;
                return add.apply(this, objects);
            };
            if (select.options.length !== 2 || document.getElementById('block-choice').hidden) return false;
            document.getElementById('clear').click();
            document.getElementById('undo').click();
            return true;
        })()""")
        assert evaluate("""(() => {
            const cubes = window.testScene.children.filter(mesh => mesh.userData.cell).sort((a,b) => a.position.x - b.position.x);
            const expected = [2, 8, 2, 8];
            return cubes.length === 4 && cubes.every((mesh, index) => {
                const type = index < 2 ? 0 : 1;
                const block = PROJECT.blocks[type];
                const source = block.textures[block.faceGroups.south + ':' + expected[index]];
                const exposed = new Map(mesh.children.map(surface => [surface.userData.face, surface.material]));
                const joinsSameType = index % 2 === 0 ? 0 : 1;
                return type === mesh.userData.type && exposed.get(4)?.map.image.src === source &&
                       !exposed.has(joinsSameType) && exposed.has(1 - joinsSameType);
            });
        })()""")
        assert evaluate("""(() => {
            const select = document.getElementById('block-type');
            select.value = '1';
            select.dispatchEvent(new Event('change'));
            document.getElementById('wall').click();
            if (!window.testScene.children.filter(mesh => mesh.userData.cell).every(mesh => mesh.userData.type === 1)) return false;
            document.getElementById('undo').click();
            const types = window.testScene.children.filter(mesh => mesh.userData.cell).map(mesh => mesh.userData.type).sort();
            return JSON.stringify(types) === '[0,0,1,1]';
        })()""")
        # Expose existing functions only in the verification copy of the HTML.
        # This exercises production material selection and scene refresh directly.
        spatial_checks = {}
        for draw_mode in ("detail", "simple", "create"):
            spatial = Project(4, "eight", draw_mode)
            spatial.current_group.spatial_blocking = True
            spatial.add_group("二维连接组")
            for index, group in enumerate(spatial.groups.values()):
                for key, stack in group.stacks.items():
                    if key != "base":
                        stack[0].image = Image.new("RGBA", (4, 4), (int(key), 100 * index, 200, 255))
            other = Project(4, "four", "detail", block_id="other_block")
            spatial_html = combined_preview_html([spatial, other]).replace(
                "  function add(x, y, z, type = selectedType) {",
                "  window.ctmVerification = {blocks, add, remove, empty, refresh, snapshot, materialFor};\n"
                "  function add(x, y, z, type = selectedType) {")
            spatial_preview = root / "验证" / f"三维连接阻挡-{draw_mode}.html"
            atomic_write(spatial_preview, spatial_html.encode("utf-8"))
            command("Page.navigate", {"url": spatial_preview.as_uri()})
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                if evaluate("document.getElementById('status')?.textContent || ''").startswith("4 "):
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("Spatial-blocking preview did not load")
            spatial_checks[draw_mode] = evaluate("""(() => {
                const test = window.ctmVerification;
                const block = PROJECT.blocks[0];
                const groups = Object.keys(block.groups);
                const faces = ['east', 'west', 'up', 'down', 'south', 'north'];
                const normals = [[1,0,0],[-1,0,0],[0,1,0],[0,-1,0],[0,0,1],[0,0,-1]];
                const axes = [[[0,1,0],[0,0,-1]], [[0,1,0],[0,0,1]], [[0,0,-1],[1,0,0]],
                              [[0,0,1],[1,0,0]], [[0,1,0],[1,0,0]], [[0,1,0],[-1,0,0]]];
                const origin = [0,2,0];
                let checks = 0;
                const require = (condition, label) => { if (!condition) throw new Error(label); checks++; };
                for (let face = 0; face < 6; face++) {
                    test.empty();
                    block.faceGroups[faces[face]] = groups[0];
                    const [north, east] = axes[face];
                    const cell = (u,v,w=0) => origin.map((value, axis) =>
                        value + u * east[axis] + v * north[axis] + w * normals[face][axis]);
                    const a = cell(0,0), b = cell(-1,0), c = cell(0,1), d = cell(-1,1), e = cell(-1,1,1);
                    const matches = (position, mask) => test.materialFor(...position, face, 0).map.image.src ===
                        block.textures[block.faceGroups[faces[face]] + ':' + block.lookup[mask]];
                    for (const position of [a,b,c,d]) test.add(...position, 0);
                    require(matches(a,137) && matches(b,19), 'original five-block example ' + face);
                    test.add(...e, 0);
                    test.refresh();
                    require(matches(a,9) && matches(b,2), 'blocked example ' + face);
                    const center = test.blocks.get(a.join(','));
                    const surface = center.children.find(child => child.userData.face === face);
                    require(surface.material === test.materialFor(...a,face,0), 'actual face material ' + face);
                    require(!test.blocks.get(d.join(',')).children.some(child => child.userData.face === face),
                            'diagonal shared face hidden ' + face);
                    block.faceGroups[faces[face]] = groups[1];
                    require(matches(a,137) && matches(b,19), 'per-group disabled ' + face);
                    block.faceGroups[faces[face]] = groups[0];
                    test.snapshot();
                    test.remove(...e);
                    test.refresh();
                    require(matches(a,137) && matches(b,19), 'remove obstruction ' + face);
                    document.getElementById('undo').click();
                    require(matches(a,9) && matches(b,2), 'undo obstruction removal ' + face);
                    test.remove(...e);
                    test.add(...e, 1);
                    test.refresh();
                    require(matches(a,137) && matches(b,19), 'different block type ' + face);
                    test.remove(...e);
                    test.add(...cell(-1,1,-1),0);
                    require(matches(a,137) && matches(b,19), 'opposite face obstruction ' + face);
                }
                test.empty();
                // Each neighbor can be absent, exposed or hidden, giving 3^8 cases.
                let exhaustive = 0;
                if (block.mode === 'detail') {
                    const offsets = [[0,1],[1,0],[0,-1],[-1,0],[1,1],[1,-1],[-1,-1],[-1,1]];
                    for (let face = 0; face < 6; face++) {
                        block.faceGroups[faces[face]] = groups[0];
                        const [north, east] = axes[face];
                        for (let code = 0; code < 6561; code++) {
                            test.blocks.clear();
                            let states = code, original = 0, hidden = 0;
                            for (let bit = 0; bit < 8; bit++) {
                                const state = states % 3;
                                states = Math.floor(states / 3);
                                if (state === 0) continue;
                                original |= 1 << bit;
                                const [u,v] = offsets[bit];
                                const neighbor = origin.map((value, axis) => value + u * east[axis] + v * north[axis]);
                                test.blocks.set(neighbor.join(','), {userData: {type: 0}});
                                if (state === 2) {
                                    hidden |= 1 << bit;
                                    const blocker = neighbor.map((value, axis) => value + normals[face][axis]);
                                    test.blocks.set(blocker.join(','), {userData: {type: 0}});
                                }
                            }
                            let expected = original & ~hidden;
                            const adjacent = [[0,1],[1,2],[2,3],[3,0]];
                            adjacent.forEach(([a,b], corner) => {
                                if ((hidden & (1 << a)) || (hidden & (1 << b))) expected &= ~(1 << (corner + 4));
                            });
                            for (const enabled of [false,true]) {
                                block.spatialBlocking[groups[0]] = enabled;
                                const mask = block.lookup[enabled ? expected : original];
                                const material = test.materialFor(...origin,face,0);
                                if (material.map.image.src !== block.textures[groups[0] + ':' + mask]) {
                                    throw new Error('Exhaustive spatial case ' + [face,code,enabled]);
                                }
                                exhaustive++;
                            }
                        }
                    }
                    test.blocks.clear();
                    block.spatialBlocking[groups[0]] = true;
                }
                test.add(...origin,0);
                test.refresh();
                return {five_block_checks: checks, exhaustive_material_checks: exhaustive};
            })()""")
            assert spatial_checks[draw_mode]["five_block_checks"] == 54
            assert evaluate("document.getElementById('error').textContent") == ""
        assert spatial_checks["detail"]["exhaustive_material_checks"] == 78732
        assert not errors, errors
        report = {"status": "PASS", "textures": 165, "offline": True,
                  "checks": ["纹理载入", "墙面", "地面", "转角", "清空", "撤回", "手动放置", "手动移除", "渲染类型", "光照切换", "网格切换"],
                  "texture_group_modes": group_checks, "six_face_materials_checked": True,
                  "create_ctm_materials_checked": True,
                  "animation_playback_checked": True,
                  "different_blocks_do_not_connect": True,
                  "shared_faces_culled": checked_faces,
                  "removed_block_faces_restored": True,
                  "double_sided_glass_pixel": through_glass,
                  "ground_contact_bottom_pixel": bottom,
                  "spatial_blocking": spatial_checks,
                  "javascript_errors": errors}
        (root / "验证" / "browser-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        if socket is not None:
            try:
                command("Browser.close")
            except Exception:
                pass
            socket.close()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)

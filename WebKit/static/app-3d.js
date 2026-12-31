/* ============================================================================
   PhotoProof 3D Particle Background
   Forensic-themed particle system with animated cubes and connecting lines.
   Responds to mouse movement and time. Gracefully degrades if WebGL unavailable.
   ============================================================================ */

(function () {
  "use strict";

  const container = document.getElementById("canvas-container");
  if (!container) return;

  // Check WebGL support
  const canvas = document.createElement("canvas");
  try {
    const gl = canvas.getContext("webgl") || canvas.getContext("experimental-webgl");
    if (!gl) {
      // Fallback: no 3D, just a subtle gradient
      container.style.background = "linear-gradient(135deg, var(--bg), var(--wash))";
      return;
    }
  } catch (e) {
    container.style.background = "linear-gradient(135deg, var(--bg), var(--wash))";
    return;
  }

  let scene, camera, renderer, particles, lines, clock, mouse, raycaster;
  let isDark = window.matchMedia("(prefers-color-scheme: dark)").matches;

  function init() {
    scene = new THREE.Scene();

    camera = new THREE.PerspectiveCamera(75, window.innerWidth / window.innerHeight, 0.1, 1000);
    camera.position.z = 15;

    renderer = new THREE.WebGLRenderer({ canvas: canvas, alpha: true, antialias: true });
    renderer.setSize(window.innerWidth, window.innerHeight);
    renderer.setPixelRatio(window.devicePixelRatio > 1 ? 2 : 1);
    renderer.setClearColor(0x000000, 0); // transparent

    container.appendChild(renderer.domElement);

    clock = new THREE.Clock();

    mouse = new THREE.Vector2();
    raycaster = new THREE.Raycaster();

    // Create particle system
    createParticles();
    createConnectionLines();

    // Event listeners
    window.addEventListener("resize", onWindowResize);
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("scroll", onScroll);

    // Theme change listener
    const mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");
    mediaQuery.addEventListener("change", (e) => {
      isDark = e.matches;
      updateParticleColors();
    });

    animate();
  }

  function createParticles() {
    const particleCount = 150;
    const geometry = new THREE.BufferGeometry();
    const positions = new Float32Array(particleCount * 3);
    const colors = new Float32Array(particleCount * 3);
    const sizes = new Float32Array(particleCount);
    const velocities = new Float32Array(particleCount * 3);

    const color1 = new THREE.Color(isDark ? "#4fd1a5" : "#0e7a57");
    const color2 = new THREE.Color(isDark ? "#5ab4ef" : "#1268be");

    for (let i = 0; i < particleCount; i++) {
      positions[i * 3] = (Math.random() - 0.5) * 20;
      positions[i * 3 + 1] = (Math.random() - 0.5) * 20;
      positions[i * 3 + 2] = (Math.random() - 0.5) * 10;

      const mixedColor = color1.clone().lerp(color2, Math.random());
      colors[i * 3] = mixedColor.r;
      colors[i * 3 + 1] = mixedColor.g;
      colors[i * 3 + 2] = mixedColor.b;

      sizes[i] = Math.random() * 2 + 1;

      velocities[i * 3] = (Math.random() - 0.5) * 0.02;
      velocities[i * 3 + 1] = (Math.random() - 0.5) * 0.02;
      velocities[i * 3 + 2] = (Math.random() - 0.5) * 0.01;
    }

    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    geometry.setAttribute("size", new THREE.BufferAttribute(sizes, 1));

    const material = new THREE.PointsMaterial({
      size: 0.15,
      vertexColors: true,
      transparent: true,
      opacity: 0.8,
      sizeAttenuation: true,
    });

    particles = new THREE.Points(geometry, material);
    particles.userData.velocities = velocities;
    particles.userData.basePositions = positions.slice();
    scene.add(particles);
  }

  function createConnectionLines() {
    const lineCount = 60;
    const geometry = new THREE.BufferGeometry();
    const positions = new Float32Array(lineCount * 2 * 3);
    const colors = new Float32Array(lineCount * 2 * 3);

    const lineColor = new THREE.Color(isDark ? "#4fd1a5" : "#0e7a57");

    for (let i = 0; i < lineCount; i++) {
      // Start point
      positions[i * 6] = (Math.random() - 0.5) * 18;
      positions[i * 6 + 1] = (Math.random() - 0.5) * 18;
      positions[i * 6 + 2] = (Math.random() - 0.5) * 8;

      // End point
      positions[i * 6 + 3] = positions[i * 6] + (Math.random() - 0.5) * 4;
      positions[i * 6 + 4] = positions[i * 6 + 1] + (Math.random() - 0.5) * 4;
      positions[i * 6 + 5] = positions[i * 6 + 2] + (Math.random() - 0.5) * 2;

      colors[i * 6] = lineColor.r;
      colors[i * 6 + 1] = lineColor.g;
      colors[i * 6 + 2] = lineColor.b;

      colors[i * 6 + 3] = lineColor.r * 0.3;
      colors[i * 6 + 4] = lineColor.g * 0.3;
      colors[i * 6 + 5] = lineColor.b * 0.3;
    }

    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));

    const material = new THREE.LineBasicMaterial({
      vertexColors: true,
      transparent: true,
      opacity: 0.25,
    });

    lines = new THREE.LineSegments(geometry, material);
    scene.add(lines);
  }

  function updateParticleColors() {
    const color1 = new THREE.Color(isDark ? "#4fd1a5" : "#0e7a57");
    const color2 = new THREE.Color(isDark ? "#5ab4ef" : "#1268be");

    // Update particle colors
    const colors = particles.geometry.attributes.color;
    for (let i = 0; i < colors.count; i++) {
      const mixedColor = color1.clone().lerp(color2, Math.random());
      colors.setXYZ(i, mixedColor.r, mixedColor.g, mixedColor.b);
    }
    colors.needsUpdate = true;

    // Update line colors
    const lineColor = new THREE.Color(isDark ? "#4fd1a5" : "#0e7a57");
    const lineColors = lines.geometry.attributes.color;
    for (let i = 0; i < lineColors.count; i += 2) {
      lineColors.setXYZ(i, lineColor.r, lineColor.g, lineColor.b);
      lineColors.setXYZ(i + 1, lineColor.r * 0.3, lineColor.g * 0.3, lineColor.b * 0.3);
    }
    lineColors.needsUpdate = true;
  }

  function onWindowResize() {
    camera.aspect = window.innerWidth / window.innerHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(window.innerWidth, window.innerHeight);
  }

  function onMouseMove(event) {
    mouse.x = (event.clientX / window.innerWidth) * 2 - 1;
    mouse.y = -(event.clientY / window.innerHeight) * 2 + 1;
  }

  function onScroll() {
    const scrollY = window.scrollY / window.innerHeight;
    // Gentle camera drift based on scroll
    if (camera) {
      camera.position.y = 15 + scrollY * 2;
      camera.lookAt(0, scrollY, 0);
    }
  }

  function animate() {
    requestAnimationFrame(animate);

    const time = clock.getElapsedTime();

    if (particles) {
      const positions = particles.geometry.attributes.position;
      const velocities = particles.userData.velocities;
      const basePositions = particles.userData.basePositions;

      // Mouse interaction
      raycaster.setFromCamera(mouse, camera);
      const intersects = raycaster.intersectObject(particles);

      for (let i = 0; i < positions.count; i++) {
        let x = positions.getX(i);
        let y = positions.getY(i);
        let z = positions.getZ(i);

        // Base floating motion
        x += Math.sin(time + i) * 0.005;
        y += Math.cos(time * 0.7 + i) * 0.005;
        z += Math.sin(time * 0.5 + i) * 0.003;

        // Mouse repulsion
        if (intersects.length > 0) {
          const dx = x - intersects[0].point.x;
          const dy = y - intersects[0].point.y;
          const dist = Math.sqrt(dx * dx + dy * dy);
          if (dist < 3) {
            const force = (3 - dist) / 3;
            x += dx * force * 0.05;
            y += dy * force * 0.05;
          }
        }

        // Velocity drift
        x += velocities[i * 3];
        y += velocities[i * 3 + 1];
        z += velocities[i * 3 + 2];

        // Boundary wrap
        if (x > 12) x = -12;
        if (x < -12) x = 12;
        if (y > 12) y = -12;
        if (y < -12) y = 12;
        if (z > 8) z = -8;
        if (z < -8) z = 8;

        positions.setXYZ(i, x, y, z);
      }
      positions.needsUpdate = true;

      particles.rotation.y = time * 0.05;
      particles.rotation.x = Math.sin(time * 0.3) * 0.1;
    }

    if (lines) {
      lines.rotation.y = time * 0.03;
      lines.rotation.x = Math.cos(time * 0.2) * 0.05;
    }

    renderer.render(scene, camera);
  }

  // Initialize when DOM is ready
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  // Expose for external control
  window.PhotoProof3D = {
    setDarkMode: (dark) => {
      isDark = dark;
      updateParticleColors();
    },
  };
})();

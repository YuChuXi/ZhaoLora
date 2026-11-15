/**
 * 蒙版画布的 GPU 操作.
 *
 * 蒙版唯一权威为 alpha 纹理的 A 通道；底图作为 RGB 纹理单独存放，显示时由
 * 片元着色器合成，不经过任何 CPU 侧中间画布. 笔刷为片元级硬边圆盘，模板合并
 * 同样在 GPU 上按交集矩形完成.
 */

import type { FloatingTemplate } from './types';

/** 顶点着色器：全屏四边形. */
const VERTEX_SHADER = `
attribute vec2 a_pos;
varying vec2 v_uv;
void main() {
  v_uv = a_pos * 0.5 + 0.5;
  gl_Position = vec4(a_pos, 0.0, 1.0);
}`;

/**
 * 片元着色器精度声明，优先 highp.
 *
 * mediump 按半精度实现时上限为 65504，画布坐标的平方和一旦超出即被
 * 置为无穷大，导致片元被错误丢弃；highp 下坐标运算无此限制.
 */
const FRAGMENT_PRECISION = `
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif`;

/** 笔刷圆盘：圆内覆盖为给定 Alpha，圆外丢弃. 距离按半径归一化后比较模长平方，平方和恒不超过 2，任意精度下无溢出. */
const DRAW_SHADER = `
${FRAGMENT_PRECISION}
uniform vec2 u_res;
uniform vec2 u_center;
uniform float u_radius;
uniform float u_alpha;
varying vec2 v_uv;
void main() {
  vec2 px = vec2(v_uv.x, 1.0 - v_uv.y) * u_res;
  vec2 d = (px - u_center) / u_radius;
  if (dot(d, d) <= 1.0) {
    gl_FragColor = vec4(1.0, 1.0, 1.0, u_alpha);
  } else {
    discard;
  }
}`;

/** 显示合成：底图与蒙版按 Alpha 合成，红色模式把透明处叠红. */
const SHOW_SHADER = `
${FRAGMENT_PRECISION}
uniform sampler2D u_rgb;
uniform sampler2D u_alpha;
uniform float u_red;
varying vec2 v_uv;
void main() {
  vec4 rgb = texture2D(u_rgb, v_uv);
  float a = texture2D(u_alpha, v_uv).a;
  if (u_red > 0.5) {
    gl_FragColor = vec4(mix(rgb.rgb, vec3(1.0, 0.0, 0.0), (1.0 - a) * 0.5), 1.0);
  } else {
    gl_FragColor = vec4(rgb.rgb, a);
  }
}`;

/** 整幅拷贝：模板合并前把当前蒙版复制到辅助纹理. */
const COPY_SHADER = `
${FRAGMENT_PRECISION}
uniform sampler2D u_src;
varying vec2 v_uv;
void main() {
  gl_FragColor = texture2D(u_src, v_uv);
}`;

/** 模板合并：按 min/max 把模板图案与当前蒙版写到交集矩形. */
const MERGE_SHADER = `
${FRAGMENT_PRECISION}
uniform sampler2D u_cur;
uniform sampler2D u_tpl;
uniform vec2 u_res;
uniform vec4 u_rect;
uniform float u_merge;
varying vec2 v_uv;
void main() {
  vec2 px = vec2(v_uv.x, 1.0 - v_uv.y) * u_res;
  float cur = texture2D(u_cur, v_uv).a;
  vec2 tuv = clamp(vec2((px.x - u_rect.x) / u_rect.z, (px.y - u_rect.y) / u_rect.w), 0.0, 1.0);
  float tpl = texture2D(u_tpl, tuv).a;
  float outA = (u_merge > 0.5) ? max(cur, tpl) : min(cur, tpl);
  gl_FragColor = vec4(1.0, 1.0, 1.0, outA);
}`;

/** 蒙版画布：WebGL 上下文与双纹理资源. */
export interface MaskSurface {
  canvas: HTMLCanvasElement;
  gl: WebGLRenderingContext;
  width: number;
  height: number;
  texRgb: WebGLTexture;
  texAlpha: WebGLTexture;
  texTemplate: WebGLTexture;
  texMerge: WebGLTexture;
  framebuffer: WebGLFramebuffer;
  mergeFramebuffer: WebGLFramebuffer;
  buffer: WebGLBuffer;
  draw: WebGLProgram;
  show: WebGLProgram;
  copy: WebGLProgram;
  merge: WebGLProgram;
  drawLoc: Record<string, WebGLUniformLocation | null>;
  showLoc: Record<string, WebGLUniformLocation | null>;
  copyLoc: Record<string, WebGLUniformLocation | null>;
  mergeLoc: Record<string, WebGLUniformLocation | null>;
}

/**
 * 编译并链接着色器程序.
 *
 * Args:
 *   gl (WebGLRenderingContext): WebGL 上下文.
 *   fragment (string): 片元着色器源码.
 *
 * Returns:
 *   WebGLProgram: 链接完成的程序.
 *
 * Raises:
 *   Error: 编译或链接失败.
 *
 * Callers:
 *   - `frontend/src/pages/paint/mask.ts:createMaskSurface`
 */
function linkProgram(gl: WebGLRenderingContext, fragment: string): WebGLProgram {
  const compile = (type: number, source: string): WebGLShader => {
    const shader = gl.createShader(type);
    if (!shader) throw new Error('无法创建着色器');
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
      throw new Error(`着色器编译失败: ${gl.getShaderInfoLog(shader) ?? ''}`);
    }
    return shader;
  };
  const program = gl.createProgram();
  if (!program) throw new Error('无法创建着色器程序');
  gl.attachShader(program, compile(gl.VERTEX_SHADER, VERTEX_SHADER));
  gl.attachShader(program, compile(gl.FRAGMENT_SHADER, fragment));
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    throw new Error(`着色器链接失败: ${gl.getProgramInfoLog(program) ?? ''}`);
  }
  return program;
}

/**
 * 创建与纹理同尺寸的纹理对象.
 *
 * Args:
 *   gl (WebGLRenderingContext): WebGL 上下文.
 *   width (number): 纹理宽.
 *   height (number): 纹理高.
 *
 * Returns:
 *   WebGLTexture: 初始化完成的空纹理.
 *
 * Callers:
 *   - `frontend/src/pages/paint/mask.ts:createMaskSurface`
 */
function createTexture(gl: WebGLRenderingContext, width: number, height: number): WebGLTexture {
  const texture = gl.createTexture();
  if (!texture) throw new Error('无法创建纹理');
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
  return texture;
}

/**
 * 在页面画布上创建 WebGL 蒙版表面并上传底图.
 *
 * 同一画布只保留一个 WebGL 上下文；换图时由调用方先 `disposeSurface` 释放
 * 纹理与程序，再把画布传进来复用上下文.
 *
 * Args:
 *   canvas (HTMLCanvasElement): 页面上的显示画布.
 *   width (number): 画布宽（与底图一致）.
 *   height (number): 画布高.
 *   base (HTMLImageElement): 底图.
 *
 * Returns:
 *   MaskSurface: WebGL 画布与资源.
 *
 * Raises:
 *   Error: WebGL 不可用或着色器初始化失败.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:loadIndex`
 */
export function createMaskSurface(
  canvas: HTMLCanvasElement,
  width: number,
  height: number,
  base: HTMLImageElement,
): MaskSurface {
  const w = Math.max(1, width);
  const h = Math.max(1, height);
  canvas.width = w;
  canvas.height = h;
  const gl = canvas.getContext('webgl', { premultipliedAlpha: false, alpha: true });
  if (!gl) throw new Error('WebGL 不可用');

  const draw = linkProgram(gl, DRAW_SHADER);
  const show = linkProgram(gl, SHOW_SHADER);
  const copy = linkProgram(gl, COPY_SHADER);
  const merge = linkProgram(gl, MERGE_SHADER);

  const buffer = gl.createBuffer();
  if (!buffer) throw new Error('无法创建顶点缓冲');
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(
    gl.ARRAY_BUFFER,
    new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]),
    gl.STATIC_DRAW,
  );

  const texRgb = createTexture(gl, w, h);
  const texAlpha = createTexture(gl, w, h);
  const texTemplate = createTexture(gl, 1, 1);
  const texMerge = createTexture(gl, w, h);

  const framebuffer = gl.createFramebuffer();
  const mergeFramebuffer = gl.createFramebuffer();
  if (!framebuffer || !mergeFramebuffer) throw new Error('无法创建帧缓冲');
  gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texAlpha, 0);
  gl.bindFramebuffer(gl.FRAMEBUFFER, mergeFramebuffer);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texMerge, 0);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);

  const surface: MaskSurface = {
    canvas,
    gl,
    width: w,
    height: h,
    texRgb,
    texAlpha,
    texTemplate,
    texMerge,
    framebuffer,
    mergeFramebuffer,
    buffer,
    draw,
    show,
    copy,
    merge,
    drawLoc: {
      res: gl.getUniformLocation(draw, 'u_res'),
      center: gl.getUniformLocation(draw, 'u_center'),
      radius: gl.getUniformLocation(draw, 'u_radius'),
      alpha: gl.getUniformLocation(draw, 'u_alpha'),
    },
    showLoc: {
      rgb: gl.getUniformLocation(show, 'u_rgb'),
      alpha: gl.getUniformLocation(show, 'u_alpha'),
      red: gl.getUniformLocation(show, 'u_red'),
    },
    copyLoc: { src: gl.getUniformLocation(copy, 'u_src') },
    mergeLoc: {
      cur: gl.getUniformLocation(merge, 'u_cur'),
      tpl: gl.getUniformLocation(merge, 'u_tpl'),
      res: gl.getUniformLocation(merge, 'u_res'),
      rect: gl.getUniformLocation(merge, 'u_rect'),
      merge: gl.getUniformLocation(merge, 'u_merge'),
    },
  };

  gl.bindTexture(gl.TEXTURE_2D, texRgb);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, base);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  return surface;
}

/**
 * 释放蒙版表面的纹理、帧缓冲、缓冲与程序.
 *
 * 画布与 WebGL 上下文保留，供下一张图继续使用.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:loadIndex`
 */
export function disposeSurface(surface: MaskSurface): void {
  const { gl } = surface;
  gl.deleteTexture(surface.texRgb);
  gl.deleteTexture(surface.texAlpha);
  gl.deleteTexture(surface.texTemplate);
  gl.deleteTexture(surface.texMerge);
  gl.deleteFramebuffer(surface.framebuffer);
  gl.deleteFramebuffer(surface.mergeFramebuffer);
  gl.deleteBuffer(surface.buffer);
  gl.deleteProgram(surface.draw);
  gl.deleteProgram(surface.show);
  gl.deleteProgram(surface.copy);
  gl.deleteProgram(surface.merge);
}

/**
 * 绑定全屏四边形与指定程序.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *   program (WebGLProgram): 目标程序.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/mask.ts:renderMask`
 *   - `frontend/src/pages/paint/mask.ts:stampDisc`
 *   - `frontend/src/pages/paint/mask.ts:applyTemplateRegion`
 */
function bindQuad(surface: MaskSurface, program: WebGLProgram): void {
  const { gl } = surface;
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, surface.buffer);
  const location = gl.getAttribLocation(program, 'a_pos');
  gl.enableVertexAttribArray(location);
  gl.vertexAttribPointer(location, 2, gl.FLOAT, false, 0, 0);
}

/**
 * 把蒙版纹理清空为全透明.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/mask.ts:fillMask`
 *   - `frontend/src/pages/paint/PaintPage.tsx:clearAll`
 */
export function clearMask(surface: MaskSurface): void {
  const { gl } = surface;
  gl.bindFramebuffer(gl.FRAMEBUFFER, surface.framebuffer);
  gl.viewport(0, 0, surface.width, surface.height);
  gl.clearColor(0, 0, 0, 0);
  gl.clear(gl.COLOR_BUFFER_BIT);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
}

/**
 * 把整幅蒙版填充为指定 Alpha.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *   value (number): 目标 Alpha（0-255）；为 0 时等价于清空.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:loadIndex`
 *   - `frontend/src/pages/paint/PaintPage.tsx:fillAll`
 *   - `frontend/src/pages/paint/PaintPage.tsx:restoreDefault`
 */
export function fillMask(surface: MaskSurface, value: number): void {
  const { gl } = surface;
  gl.bindFramebuffer(gl.FRAMEBUFFER, surface.framebuffer);
  gl.viewport(0, 0, surface.width, surface.height);
  gl.clearColor(1, 1, 1, Math.max(0, Math.min(255, value)) / 255);
  gl.clear(gl.COLOR_BUFFER_BIT);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
}

/**
 * 上传一张蒙版 PNG，作为新的 Alpha 通道.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *   image (HTMLImageElement): 蒙版图（A 通道有效）.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:loadIndex`
 *   - `frontend/src/pages/paint/PaintPage.tsx:reloadCurrentMask`
 */
export function uploadMask(surface: MaskSurface, image: HTMLImageElement): void {
  const { gl } = surface;
  gl.bindTexture(gl.TEXTURE_2D, surface.texAlpha);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
}

/**
 * 在指定位置落下一个圆盘笔刷，把圆内 Alpha 覆盖为给定值.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *   cx (number): 圆心 x（画布坐标）.
 *   cy (number): 圆心 y.
 *   radius (number): 半径（画布像素）.
 *   value (number): 目标 Alpha（0-255）.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/mask.ts:strokeLine`
 *   - `frontend/src/pages/paint/PaintPage.tsx:paintDisc`
 */
export function stampDisc(
  surface: MaskSurface,
  cx: number,
  cy: number,
  radius: number,
  value: number,
): void {
  const { gl } = surface;
  gl.bindFramebuffer(gl.FRAMEBUFFER, surface.framebuffer);
  gl.viewport(0, 0, surface.width, surface.height);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ZERO);
  bindQuad(surface, surface.draw);
  gl.uniform2f(surface.drawLoc.res, surface.width, surface.height);
  gl.uniform2f(surface.drawLoc.center, cx, cy);
  gl.uniform1f(surface.drawLoc.radius, radius);
  gl.uniform1f(surface.drawLoc.alpha, Math.max(0, Math.min(255, value)) / 255);
  gl.enable(gl.SCISSOR_TEST);
  const x = Math.max(0, Math.floor(cx - radius - 1));
  const y = Math.max(0, Math.floor(surface.height - cy - radius - 1));
  const w = Math.min(surface.width - x, Math.ceil(2 * radius + 2));
  const h = Math.min(surface.height - y, Math.ceil(2 * radius + 2));
  gl.scissor(x, y, w, h);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  gl.disable(gl.SCISSOR_TEST);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
}

/**
 * 沿两点间直线逐像素落笔，填满采样间隙.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *   x0 (number): 起点 x.
 *   y0 (number): 起点 y.
 *   x1 (number): 终点 x.
 *   y1 (number): 终点 y.
 *   radius (number): 半径（画布像素）.
 *   value (number): 目标 Alpha（0-255）.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:paintSegment`
 */
export function strokeLine(
  surface: MaskSurface,
  x0: number,
  y0: number,
  x1: number,
  y1: number,
  radius: number,
  value: number,
): void {
  const distance = Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0), 1);
  const steps = Math.ceil(distance);
  for (let i = 0; i <= steps; i += 1) {
    const t = i / steps;
    stampDisc(
      surface,
      Math.round(x0 + (x1 - x0) * t),
      Math.round(y0 + (y1 - y0) * t),
      radius,
      value,
    );
  }
}

/**
 * 回读整幅蒙版的 Alpha 通道.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *
 * Returns:
 *   Uint8Array: 长度 w*h 的 Alpha 值（自上而下行序）.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:saveMask`
 */
export function readAlpha(surface: MaskSurface): Uint8Array {
  const { gl } = surface;
  const { width, height } = surface;
  gl.bindFramebuffer(gl.FRAMEBUFFER, surface.framebuffer);
  const pixels = new Uint8Array(width * height * 4);
  gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  const alpha = new Uint8Array(width * height);
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      alpha[y * width + x] = pixels[((height - 1 - y) * width + x) * 4 + 3];
    }
  }
  return alpha;
}

/**
 * 回读画布局部矩形的蒙版，构造 RGB 恒白的 RGBA 数据.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *   x (number): 左边界（含）.
 *   y (number): 上边界（含）.
 *   w (number): 宽.
 *   h (number): 高.
 *
 * Returns:
 *   Uint8ClampedArray: 长度 w*h*4 的图案数据（A 为蒙版值）.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:confirmCapture`
 */
export function readMaskRegion(
  surface: MaskSurface,
  x: number,
  y: number,
  w: number,
  h: number,
): Uint8ClampedArray {
  const { gl } = surface;
  const raw = new Uint8Array(w * h * 4);
  gl.bindFramebuffer(gl.FRAMEBUFFER, surface.framebuffer);
  gl.readPixels(x, surface.height - (y + h), w, h, gl.RGBA, gl.UNSIGNED_BYTE, raw);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  const data = new Uint8ClampedArray(w * h * 4);
  for (let row = 0; row < h; row += 1) {
    const source = (h - 1 - row) * w * 4;
    const target = row * w * 4;
    for (let col = 0; col < w; col += 1) {
      data[target + col * 4] = 255;
      data[target + col * 4 + 1] = 255;
      data[target + col * 4 + 2] = 255;
      data[target + col * 4 + 3] = raw[source + col * 4 + 3];
    }
  }
  return data;
}

/**
 * 把未确认模板按 min/max 合并到当前蒙版的交集区域.
 *
 * 同一纹理不能同时作为渲染目标与采样源，先把蒙版拷贝到辅助纹理，再在帧缓冲上
 * 由片元着色器按交集矩形合成写回.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *   floating (FloatingTemplate): 未确认实例几何与图案.
 *   isMax (boolean): true 为 max 合并，false 为 min 合并.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:applyFloatingTemplate`
 */
export function applyTemplateRegion(
  surface: MaskSurface,
  floating: FloatingTemplate,
  isMax: boolean,
): void {
  const data = floating.data;
  if (!data || floating.w <= 0 || floating.h <= 0) return;
  const x0 = Math.max(0, Math.floor(floating.rx));
  const y0 = Math.max(0, Math.floor(floating.ry));
  const x1 = Math.min(surface.width, Math.ceil(floating.rx + floating.rw));
  const y1 = Math.min(surface.height, Math.ceil(floating.ry + floating.rh));
  const tw = x1 - x0;
  const th = y1 - y0;
  if (tw <= 0 || th <= 0) return;
  const { gl } = surface;

  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  gl.bindTexture(gl.TEXTURE_2D, surface.texTemplate);
  gl.texImage2D(
    gl.TEXTURE_2D,
    0,
    gl.RGBA,
    floating.w,
    floating.h,
    0,
    gl.RGBA,
    gl.UNSIGNED_BYTE,
    data,
  );

  gl.bindFramebuffer(gl.FRAMEBUFFER, surface.mergeFramebuffer);
  gl.viewport(0, 0, surface.width, surface.height);
  gl.disable(gl.BLEND);
  bindQuad(surface, surface.copy);
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, surface.texAlpha);
  gl.uniform1i(surface.copyLoc.src, 0);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

  gl.bindFramebuffer(gl.FRAMEBUFFER, surface.framebuffer);
  gl.viewport(0, 0, surface.width, surface.height);
  gl.scissor(x0, surface.height - (y0 + th), tw, th);
  gl.enable(gl.SCISSOR_TEST);
  bindQuad(surface, surface.merge);
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, surface.texMerge);
  gl.uniform1i(surface.mergeLoc.cur, 0);
  gl.activeTexture(gl.TEXTURE1);
  gl.bindTexture(gl.TEXTURE_2D, surface.texTemplate);
  gl.uniform1i(surface.mergeLoc.tpl, 1);
  gl.uniform2f(surface.mergeLoc.res, surface.width, surface.height);
  gl.uniform4f(
    surface.mergeLoc.rect,
    floating.rx,
    floating.ry,
    floating.rw,
    floating.rh,
  );
  gl.uniform1f(surface.mergeLoc.merge, isMax ? 1 : 0);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  gl.disable(gl.SCISSOR_TEST);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
}

/**
 * 把底图与蒙版合成到画布上.
 *
 * Args:
 *   surface (MaskSurface): 蒙版画布.
 *   redMode (boolean): 是否框选红色模式.
 *
 * Returns:
 *   void: 无返回值.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:drawDisplay`
 */
export function renderMask(surface: MaskSurface, redMode: boolean): void {
  const { gl } = surface;
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  gl.viewport(0, 0, surface.width, surface.height);
  gl.disable(gl.BLEND);
  bindQuad(surface, surface.show);
  gl.uniform1f(surface.showLoc.red, redMode ? 1 : 0);
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, surface.texRgb);
  gl.uniform1i(surface.showLoc.rgb, 0);
  gl.activeTexture(gl.TEXTURE1);
  gl.bindTexture(gl.TEXTURE_2D, surface.texAlpha);
  gl.uniform1i(surface.showLoc.alpha, 1);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
}

/**
 * 把 Alpha 通道编码为 PNG 字节；RGB 恒 0，后端仅读取 A 通道.
 *
 * Args:
 *   alpha (Uint8Array): 长度 w*h 的 Alpha 值.
 *   w (number): 画布宽.
 *   h (number): 画布高.
 *
 * Returns:
 *   Promise<Blob>: PNG 字节.
 *
 * Callers:
 *   - `frontend/src/pages/paint/PaintPage.tsx:saveMask`
 */
export function alphaToPngBlob(
  alpha: Uint8Array,
  w: number,
  h: number,
): Promise<Blob> {
  const canvas = document.createElement('canvas');
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('无法创建蒙版导出画布');
  const image = ctx.createImageData(w, h);
  for (let i = 0; i < alpha.length; i += 1) {
    const offset = i * 4;
    image.data[offset] = 0;
    image.data[offset + 1] = 0;
    image.data[offset + 2] = 0;
    image.data[offset + 3] = alpha[i];
  }
  ctx.putImageData(image, 0, 0);
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error('PNG 编码失败'));
    }, 'image/png');
  });
}

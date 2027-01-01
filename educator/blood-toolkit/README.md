# btk: blood-toolkit v0

A 2D motion-graphics toolkit in pure Blood 0.0.30. A scene is a function of time that draws on a
float canvas; the runner writes raw RGBA frames to stdout and ffmpeg encodes them.

## Build and render

```sh
./build.sh                                   # btk.demo.main -> demo_bin
./build.sh btk.myscene.main "$PWD/my_bin"    # another scene
./render.sh still 1.5 out/a.png              # one frame at t = 1.5 s
./render.sh video out/a.mp4                  # 1080p60 H.264
W=1280 H=720 FPS=30 ./render.sh video out/preview.mp4
BIN=$PWD/my_bin ./render.sh still 42 out/b.png
```

Both scripts go through `../run_sandboxed.sh`, which appends timings to `render_log.jsonl`. Run one
at a time. Tests: `../run_sandboxed.sh "$PWD" test -- ~/.blood/bin/blood --db "$PWD/../cache/blood_db" test`.

Scene binaries accept `--width W --height H --fps F --duration SEC | --frames N --at SEC
--range START END --step K`. `--range` is in frames and leaves `END` out. `--at` writes one frame.
`--step K` writes every Kth frame, so divide the encoder's frame rate by K to keep real-time speed.

## Writing a scene

Create `src/myscene.blood`. Scene code stays in `namespace btk`, so toolkit names need no prefix.
Blood only lets a function called `main` provide the host, hence the small second namespace.

```blood
namespace btk

pub fn myscene() needs { std.sys.Fs, std.sys.Stdio, std.sys.Env } fails { std.sys.IoError, BadArgs } {
    let tl = Timeline.new()
    tl.then("intro", 4.0)
    tl.then("proof", 20.0)
    run_scene(1920, 1080, 60.0, tl.total,
        { (mut c: Canvas) -> () =>            // painted once, restored before every frame
            bg_vertical(mut c, BG, BG.darken(0.3))
            bg_vignette(mut c, 0.4)
        },
        { (mut c: Canvas, f: Fonts, t: f64) -> () =>
            let b = tl.beat("intro")
            draw_text(mut c, f, BOLD, 64.0, 960.0, 540.0, "Hello", TEXT, b.fade(t, 0.4, 0.4), Align.Center)
        })?
}

namespace btk.myscene
pub fn main() fails { std.sys.IoError, btk.BadArgs } { provide { std.sys.Host } { btk.myscene()? } }
```

Rules of thumb:
- Coordinates are design units (here 1920x1080), y down. Other output sizes scale uniformly; with a
  different aspect ratio the design sits top-left and the rest shows background.
- Draw order is paint order: shadow, glow, fill, stroke, text.
- Keep everything a pure function of `t`. Use `rand01(seed, i)` for randomness.
- Top-level names share one namespace across scenes, so prefix helpers (`myscene_bars`).

## API quick reference

`c` is `mut c: Canvas`, `f` is `Fonts`, `col` is `Rgb`, `a` is alpha 0..1, `p` is a `Pt`, `r` is a `Rect`.

| Module | Contents |
|---|---|
| `color` | `rgb(hex)` `rgba(hex, a)` `.mix(to, t)` `.lighten(t)` `.darken(t)`; `BG SURFACE BORDER TEXT MUTED CYAN AMBER EMERALD CORAL VIOLET WHITE BLACK` |
| `anim` | `clamp lerp inv_lerp remap smoothstep`; `seg(t, t0, t1)` `fade(t, in0, in1, out0, out1)`; `ease_{in,out,in_out}_{quad,cubic}` `ease_out_{expo,back,elastic}` `spring_ease`; `pt(x, y)` with `.add .sub .mul .len .dist .norm .perp .rot .lerp`; `rect(x, y, w, h)` with `.center .inflate`; `Transform2D { translate, scale, rotate, pivot }` with `.apply .apply_all`; `rand01(seed, i)` |
| `canvas` | `bg_solid bg_vertical bg_radial bg_vignette bg_dot_grid bg_line_grid`; `Canvas.new .width .height .copy_from .quantise`; `blend_px add_px`; kernels for custom shapes: `shade_box shade_frame shade_segment mask_segment mask_paint fill_path` |
| `shapes` | `fill_circle(c, p, r, col, a)` `stroke_circle(c, p, r, width, col, a)` `fill_ring(c, p, inner, outer, col, a)` `fill_rect(c, r, col, a)` `fill_round_rect(c, r, radius, col, a)` `stroke_round_rect(c, r, radius, width, col, a)` `draw_line(c, p, q, width, col, a)` `draw_taper` `draw_dashed_line(c, p, q, width, dash, gap, col, a)` `draw_arrow(c, p, q, width, head, col, a)` `draw_polyline(c, pts, width, col, a)` `draw_polyline_progress(.., progress)` `draw_cubic_bezier(c, p, c1, c2, q, width, col, a, progress)` `fill_polygon(c, pts, col, a)` |
| `font` | `draw_text(c, f, face, size, x, baseline_y, text, col, a, Align.Left)` `draw_text_vertical` `measure_text(f, face, size, text)` `fmt_num(v, decimals)`; faces `REGULAR BOLD MEDIUM MONO MONO_BOLD` |
| `effects` | `glow_circle(c, p, r, spread, col, a)` `glow_segment` `glow_polyline` `glow_round_rect` `soft_shadow_round_rect(c, r, radius, blur, dy, a)` `soft_shadow_circle` `motion_blur_dot(c, p, vel, r, shutter, col, a)` `motion_blur_capsule`; `draw_particles(c, ParticleStream { count: 40, ..stream(p, q) }, t, a)` and `stream_curve` |
| `charts` | `draw_axes(c, f, AxesConfig, progress, a)` `draw_bar_chart(c, f, plot, bars, BarStyle, progress, a)` `draw_line_chart(c, f, axes, data, LineStyle, progress, a)` `draw_callout`; `AxesConfig.map(x, y)` places annotations in data coordinates |
| `runner` | `run_scene`; `Timeline.new .then(name, dur) .beat(name)`; `Beat` with `.local .progress .active .fade .dur` |

`src/demo.blood` uses every module and is the best example to copy from.

## Performance

- The 3 s demo at 1920x1080, 60 fps: about 2.5 s to render (14 ms per frame, one thread, 85 MB) and
  about 4.2 s including H.264 encoding.
- Cost follows painted area. Put still cards, shadows and grids in the background closure.
- Long lines are culled row by row and outlines skip their hollow centre. Big glows, shadows and
  full-screen fills in the frame closure are what cost the most.
- Colours are blended in f32 and dithered with fixed noise, so gradients survive 8-bit H.264.

## Gaps

- No equation layout. Inline symbols work (`×`, `²`, `√`, `σ`), but there is no fraction bar or root
  bar over its contents.
- Fonts come from macOS system files (`HelveticaNeue.ttc`, `Menlo.ttc`), so other systems do not
  work. Helvetica Neue has no arrows; missing glyphs are drawn from Menlo. Left-to-right text on one
  line only: no wrapping, ligatures, GPOS kerning or colour emoji.
- CPU only and single-threaded. No image loading, no clipping masks, no group opacity (pass `a` to
  each call), and no audio.
- Blending is in sRGB, not linear light.
- Charts: no negative bars, stacked bars, log scales or legends. Lines are straight between points,
  so sample curves densely.
- The palette is not colour-blind safe as a whole: emerald beside coral is hard to tell apart with
  deuteranopia. Label series directly and avoid that pair.
- `Timeline.beat` stops the program on an unknown name without printing the name.

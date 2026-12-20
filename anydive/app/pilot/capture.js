const { primarySource } = require("../screen-frame");
const path = require("node:path");
function bridge() {
  if (process.platform !== "darwin") return null;
  try {
    const lib = require("koffi").load(
      path.join(process.resourcesPath, "Screen.dylib"),
    );
    return {
      start: lib.func("void anydive_start(uint32_t)"),
      stop: lib.func("void anydive_stop(void)"),
      time: lib.func("double anydive_time(void)"),
      read: lib.func(
        "int anydive_read(uint32_t, double, int, int, int, int, void *, int)",
      ),
    };
  } catch {
    return null;
  }
}
const jpeg = (buffer) => "data:image/jpeg;base64," + buffer.toString("base64");
class Capture {
  constructor({ screen, capturer, api = bridge() }) {
    this.screen = screen;
    this.capturer = capturer;
    this.api = api;
  }
  displays() {
    const p = this.screen.getPrimaryDisplay();
    return [p, ...this.screen.getAllDisplays().filter((d) => d.id !== p.id)];
  }
  select(index = 1) {
    const d = this.displays()[index - 1];
    if (!d) throw Error("Display not available.");
    if (this.display?.id !== d.id) {
      this.stop();
      this.display = d;
      this.index = index;
      this.api?.start(d.id);
      this.fence();
    }
  }
  fence() {
    this.after = this.api?.time() ?? performance.now();
  }
  stop() {
    if (this.display) this.api?.stop();
    this.display = null;
  }
  async image(region, signal) {
    signal.throwIfAborted();
    const d = this.display,
      started = performance.now();
    const { x = 0, y = 0, w = 0, h = 0 } = region || {};
    if (this.api) {
      const data = Buffer.allocUnsafe((w ? 24 : 4) * 1024 * 1024);
      const fence = this.after;
      const count = await new Promise((resolve, reject) =>
        this.api.read.async(
          d.id,
          fence,
          x,
          y,
          w,
          h,
          data,
          data.length,
          (error, n) => (error ? reject(error) : resolve(n)),
        ),
      );
      signal.throwIfAborted();
      if (count > 0 && count <= data.length - 16) {
        const age = this.api.time() - data.readDoubleLE(0);
        return {
          url: jpeg(data.subarray(16, 16 + count)),
          age,
          encode: data.readDoubleLE(8),
          source: "stream",
        };
      }
    }
    const scale = w
      ? d.scaleFactor
      : Math.min(
          d.scaleFactor,
          1440 / Math.max(d.bounds.width, d.bounds.height),
        );
    const sources = await this.capturer.getSources({
      types: ["screen"],
      thumbnailSize: {
        width: Math.round(d.bounds.width * scale),
        height: Math.round(d.bounds.height * scale),
      },
    });
    signal.throwIfAborted();
    let image = primarySource(sources, d)?.thumbnail;
    if (!image || image.isEmpty())
      throw Error("Could not capture the main display.");
    if (w) {
      const size = image.getSize();
      image = image.crop({
        x: Math.floor((x * size.width) / 1000),
        y: Math.floor((y * size.height) / 1000),
        width: Math.max(1, Math.floor((w * size.width) / 1000)),
        height: Math.max(1, Math.floor((h * size.height) / 1000)),
      });
    }
    const t = performance.now(),
      url = jpeg(image.toJPEG(w ? 93 : 78));
    return {
      url,
      age: performance.now() - started,
      encode: performance.now() - t,
      source: "snapshot",
    };
  }
  async frame(region, signal) {
    const t = performance.now();
    const full = await this.image(null, signal);
    const images = [full.url];
    if (region?.w) {
      const before = performance.now();
      const crop = await this.image(region, signal);
      images.push(crop.url);
      full.age += performance.now() - before;
      full.encode += crop.encode;
    }
    const point = this.screen.getCursorScreenPoint(),
      b = this.display.bounds;
    const time = Math.round(performance.now());
    // Do not report coordinates from a different display or outside a scoped window.
    const dx = point.x - b.x,
      dy = point.y - b.y;
    const cursor =
      dx >= 0 && dy >= 0 && dx < b.width && dy < b.height
        ? [
            Math.round((1000 * dx) / b.width),
            Math.round((1000 * dy) / b.height),
          ]
        : null;
    const displayIds = this.displays().map((_, i) => i + 1);
    return {
      images,
      meta: {
        time,
        frameTime: Math.round(time - full.age),
        display: this.index,
        displays: displayIds,
        coordinate_system: "normalized_1000",
        cursor,
        crop: region?.w ? [region.x, region.y, region.w, region.h] : undefined,
      },
      metrics: {
        source: full.source,
        age: full.age,
        encode: full.encode,
        capture: performance.now() - t,
      },
    };
  }
}
module.exports = { Capture };

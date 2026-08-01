# Vendored: esp-web-tools

Self-contained browser bundle of [esp-web-tools](https://github.com/esphome/esp-web-tools),
served from `/static/vendor/esp-web-tools/install-button.js` by the
dashboard so the in-browser ESP32-CAM flasher works without internet
access (no unpkg / CDN round-trip).

## Version

- **10.2.1** (Jan 2026) — the source tarball was
  `https://registry.npmjs.org/esp-web-tools/-/esp-web-tools-10.2.1.tgz`
  extracted to `dist/web/` and copied here verbatim.

## How to update

```bash
cd /tmp && curl -sL -o esp-web-tools.tgz \
    https://registry.npmjs.org/esp-web-tools/-/esp-web-tools-<VERSION>.tgz
tar -xzf esp-web-tools.tgz
rm -rf <repo>/src/ppl_counter/dashboard/static/vendor/esp-web-tools/*
cp package/dist/web/* <repo>/src/ppl_counter/dashboard/static/vendor/esp-web-tools/
```

The files in `dist/web/` are already minified and import each other via
relative paths, so no further bundling step is required. Keep this
README and refresh the version note above when you bump.

## License

Apache-2.0. See [LICENSE](LICENSE) and the
[upstream project](https://github.com/esphome/esp-web-tools).

## install

### linux (reap)

```sh
reap install -a 'human-cdp-*' github.com/khimaros/libhuman
reap install -a 'human-serve-*' github.com/khimaros/libhuman
```

### manual

download the archive for your platform (`human-cdp`, `human-serve`, or the `libhuman` C/FFI library bundle with `libhuman.so`, `libhuman.a`, and `libhuman.h`), verify checksums, and extract:

```sh
sha256sum -c SHA256SUMS --ignore-missing
tar -xzf human-cdp-<version>-<target>.tar.gz
```

## quick start

```sh
human-cdp --version
google-chrome --remote-debugging-port=9222
human-cdp --model heuristic
human-serve --version
```

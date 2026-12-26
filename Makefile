CC ?= cc
CFLAGS ?= -O2 -g
WARN = -std=gnu11 -Wall -Wextra -Werror
ALSA_CFLAGS := $(shell pkg-config --cflags alsa)
ALSA_LIBS := $(shell pkg-config --libs alsa)
PYTHON ?= python3

.PHONY: all test fixtures clean
all: build/libasound_module_pcm_bpassess.so build/libbp_exclusive.so

build:
	mkdir -p $@

build/libasound_module_pcm_bpassess.so: native/sink.c | build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) $(ALSA_CFLAGS) -fPIC -DPIC -shared -o $@ $< $(LDFLAGS) $(ALSA_LIBS)

build/libbp_exclusive.so: native/exclusive.c | build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) $(ALSA_CFLAGS) -fPIC -shared -o $@ $< $(LDFLAGS) -ldl -pthread

build/play: tests/play.c | build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARN) $(ALSA_CFLAGS) -o $@ $< $(LDFLAGS) $(ALSA_LIBS)

test: all build/play
	$(PYTHON) -m unittest discover -s tests -v

fixtures:
	$(PYTHON) -m bp_assess generate --zip dist/bp-assess-fixtures.zip

clean:
	rm -rf build

# Optional bridge. Requires a built Kalinka renderer and its development deps.
RENDERER ?= ../KalinkaPlayer/packages/kalinka-renderer
RENDERER_BUILD ?= $(RENDERER)/build
AUDIO_DEPS = spdlog alsa flac++ vorbisfile libxml-2.0 libcurl curlpp libhwy
.PHONY: kalinka
kalinka: all
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -std=c++23 -I$(RENDERER)/src/native_player \
	    -I$(RENDERER)/src $$(pkg-config --cflags $(AUDIO_DEPS)) native/kalinka.cpp \
	    -o build/kalinka-probe $(LDFLAGS) -L$(RENDERER_BUILD) -lkalinka_native_player \
	    -lkalinka_audio_graph -lkalinka_pffft $$(pkg-config --libs $(AUDIO_DEPS)) \
	    -lfaad -lmpcdec -lsoxr -pthread

ARCH ?= $(shell uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')
LIBDIR ?= build
STRIP ?= strip
.PHONY: package
package: all
	mkdir -p dist/bp-assess-linux-$(ARCH)/build
	cp bp-assess README.md dist/bp-assess-linux-$(ARCH)/
	mkdir -p dist/bp-assess-linux-$(ARCH)/bp_assess
	cp bp_assess/*.py dist/bp-assess-linux-$(ARCH)/bp_assess/
	cp $(LIBDIR)/libasound_module_pcm_bpassess.so $(LIBDIR)/libbp_exclusive.so dist/bp-assess-linux-$(ARCH)/build/
	$(STRIP) --strip-unneeded dist/bp-assess-linux-$(ARCH)/build/*.so
	tar --exclude=__pycache__ -C dist -czf dist/bp-assess-linux-$(ARCH).tar.gz bp-assess-linux-$(ARCH)

# Native Debian 13 build. Release tags supply VERSION without the leading v.
VERSION ?= 0.0.0~local
.PHONY: deb
deb: all
	./packaging/build-deb.sh "$(VERSION)"

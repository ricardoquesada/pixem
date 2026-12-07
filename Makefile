SHELL := /bin/bash

.PHONY: all run dist icon resources lupdate lrelease venv docs-venv docs-serve docs-build format lint tests clean purge help

# On macOS with Homebrew Cairo, allow cairosvg/cairocffi to load libcairo.2.dylib without affecting Linux CI.
CAIRO_ENV := $(if $(wildcard /opt/homebrew/lib),DYLD_FALLBACK_LIBRARY_PATH="/opt/homebrew/lib:$${DYLD_FALLBACK_LIBRARY_PATH}",)

all: help

run:
	pyside6-project run

dist: resources
	pyinstaller --clean --noconfirm pixem.spec

icon:
	mkdir -p src/res/Pixem.iconset
	sips -z 16 16     src/res/logo512.png --out src/res/Pixem.iconset/icon_16x16.png
	sips -z 32 32     src/res/logo512.png --out src/res/Pixem.iconset/icon_16x16@2x.png
	sips -z 32 32     src/res/logo512.png --out src/res/Pixem.iconset/icon_32x32.png
	sips -z 64 64     src/res/logo512.png --out src/res/Pixem.iconset/icon_32x32@2x.png
	sips -z 128 128   src/res/logo512.png --out src/res/Pixem.iconset/icon_128x128.png
	sips -z 256 256   src/res/logo512.png --out src/res/Pixem.iconset/icon_128x128@2x.png
	sips -z 256 256   src/res/logo512.png --out src/res/Pixem.iconset/icon_256x256.png
	sips -z 512 512   src/res/logo512.png --out src/res/Pixem.iconset/icon_256x256@2x.png
	sips -z 512 512   src/res/logo512.png --out src/res/Pixem.iconset/icon_512x512.png
	sips -z 1024 1024 src/res/logo512.png --out src/res/Pixem.iconset/icon_512x512@2x.png
	iconutil -c icns src/res/Pixem.iconset -o src/res/Pixem.icns
	rm -rf src/res/Pixem.iconset

resources: lrelease
	pyside6-rcc src/res/resources.qrc -o src/res/rc_resources.py

lupdate:
	pyside6-lupdate ./src/*.py -ts src/res/translations/*/*.ts

lrelease:
	pyside6-lrelease ./src/res/translations/*/*.ts

venv:
	rm -rf venv
	python3 -m venv venv
	source venv/bin/activate && pip install -r requirements-dev.txt

docs-venv:
	rm -rf docs/venv
	python3 -m venv docs/venv
	docs/venv/bin/pip install -r docs/requirements.txt

docs-serve:
	NO_MKDOCS_2_WARNING=1 $(CAIRO_ENV) docs/venv/bin/mkdocs serve

docs-build:
	NO_MKDOCS_2_WARNING=1 $(CAIRO_ENV) docs/venv/bin/mkdocs build --strict

format:
	black --extend-exclude 'rc_resources\.py' --line-length=100 src tests

lint:
	ruff check --line-length=100 --fix --exclude src/res/rc_resources.py src tests

tests:
	QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -p "test*.py"

clean:
	pyside6-project clean

purge: clean
	rm -rf venv
	rm -rf dist
	rm -rf docs/venv
	rm -rf site

help:
	echo "Options: run, resources, venv, docs-venv, docs-serve, docs-build, format, lint, tests, clean"

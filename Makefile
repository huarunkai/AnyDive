PYTHON ?= python3

.PHONY: help mac dmg apk mobile rua test test-desktop test-mobile test-rua
help:
	@echo "AnyDive: mac, dmg  |  Android phone: phone-apk, phone  |  AndroidWorld: apk, mobile  |  Robotics: rua  |  Checks: test, test-desktop, test-mobile, test-rua"

mac:
	npm --prefix anydive run pack:mac

dmg:
	npm --prefix anydive run dmg:mac

apk:
	./mobile_anydive/android_app/build.sh

mobile:
	$(PYTHON) -m mobile_anydive $(ARGS)

rua:
	$(PYTHON) -m benchmarks $(or $(ARGS),list)

test: test-desktop test-mobile test-rua

test-desktop:
	npm --prefix anydive test

test-mobile:
	$(PYTHON) -B -m unittest discover -s mobile_anydive -t . -q

test-rua:
	$(PYTHON) -B -m unittest discover -s benchmarks/tests -q

.PHONY: phone-apk phone-release phone-vision phone
phone-apk:
	./mobile_anydive/android_native/build.sh

phone-release:
	./mobile_anydive/android_native/build.sh --release

phone-vision: mobile_anydive/native/.build/anydive-vision

mobile_anydive/native/.build/anydive-vision: mobile_anydive/native/ScreenText.swift
	mkdir -p $(@D)
	swiftc -O -module-cache-path "$(@D)/swift-cache" "$<" -o "$@"

phone: phone-vision
	$(PYTHON) -B -m mobile_anydive.native.phone $(ARGS)

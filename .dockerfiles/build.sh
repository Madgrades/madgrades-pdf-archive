#!/bin/bash
# Build the legacy extractor (the one with MySQL output) and run it over the archived PDFs.
set -euo pipefail

# Java and Maven come with the base image; only git is missing.
apt-get update
apt-get install -y --no-install-recommends git
rm -rf /var/lib/apt/lists/*

git clone https://github.com/Madgrades/madgrades-extractor-legacy madgrades-extractor
(cd madgrades-extractor && mvn -q install)

java -jar \
  -Xmx6g \
  madgrades-extractor/target/madgrades-final*.jar \
  -reports ./src \
  -out ./tables \
  -f MYSQL

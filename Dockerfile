# Debian 11 (the old bitnami/minideb:bullseye base) left security.debian.org,
# so its JDK and Maven packages 404. This image ships both.
FROM maven:3.9-eclipse-temurin-17 AS build
LABEL org.opencontainers.image.source="https://github.com/Madgrades/madgrades-pdf-archive"
WORKDIR /build
COPY . ./src
RUN ./src/.dockerfiles/build.sh
CMD ["./src/.dockerfiles/copy-to-mnt.sh"]

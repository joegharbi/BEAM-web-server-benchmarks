# Spring Boot reference server: same two-stage pattern as the other Java servers (java-loop/)
# Stage 1: build with Maven on Eclipse Temurin JDK 27
FROM maven:3.10.0-eclipse-temurin-27 AS builder

WORKDIR /build
COPY pom.xml .
RUN mvn -q -B dependency:go-offline
COPY src ./src
RUN mvn -q -B package -DskipTests

# Stage 2: minimal runtime, trixie-slim + same apt list as all containers. The whole Java runtime of the builder:
# jdeps cannot list the modules of a Spring Boot jar (its libraries are nested jars), so it is not trimmed.
FROM debian:trixie-slim

RUN apt-get update && apt-get install -y \
    libncurses6 \
    libssl3t64 \
    ca-certificates \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Server contract (framework README): the program and its runtime under /app
COPY --from=builder /opt/java/openjdk /app/jre
COPY --from=builder /build/target/app.jar /app/app.jar

# Runtime options come from JAVA_TOOL_OPTIONS, Spring settings from their environment names
# (server.tomcat.max-keep-alive-requests = SERVER_TOMCAT_MAXKEEPALIVEREQUESTS); ERL_FLAGS variants do not apply here
LABEL wseb.options="JAVA_TOOL_OPTIONS"

# What this server is, for the results index and the graphs (README: server contract)
LABEL wseb.language="java" wseb.language_version="27" \
      wseb.runtime="jvm" wseb.runtime_version="Temurin 27" \
      wseb.kind="framework" wseb.framework="spring-boot" wseb.framework_version="4.1.2"

EXPOSE 8001

COPY start.sh /start.sh
RUN chmod +x /start.sh

CMD ["/start.sh"]

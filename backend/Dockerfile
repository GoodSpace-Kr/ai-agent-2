FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /build
COPY pom.xml .
COPY src/ src/
RUN mvn -B -Ppostgres -DforkCount=0 package
FROM eclipse-temurin:21-jre-jammy
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY --from=build /build/target/factor-backend-1.0.0.jar /srv/app.jar
USER 1000:1000
ENTRYPOINT ["java","-jar","/srv/app.jar"]

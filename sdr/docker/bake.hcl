# The five images, built together. The release does it like this, and the tests of a pull
# request (.github/actions/sdr-images). From the repository's root:
#
#   docker buildx bake --file sdr/docker/bake.hcl --load
#
# "docker compose build" makes the same ones, but for those labels that name a release.

variable "REGISTRY" { default = "" } # "ghcr.io/somebody/"
variable "TAG" { default = "local" } # empty: a name without a tag, to push by digest
variable "VERSION" { default = "" }
variable "REVISION" { default = "" }

group "default" {
  targets = ["service", "agent", "decoders", "mqtt", "web"]
}

target "service" {
  name       = image
  matrix     = { image = ["service", "agent", "decoders", "mqtt", "web"] }
  context    = "sdr"
  dockerfile = "docker/Dockerfile"
  target     = image
  # Two files that the console shares with the app.
  contexts = { app = "bridge/biscuit_bridge/webui_app/static" }
  # "service" has no name of its own in the image, because most of the platform is in it.
  tags = [join(":", compact(["${REGISTRY}cookie-jar-sdr${image == "service" ? "" : "-${image}"}", TAG]))]
  labels = {
    "org.opencontainers.image.version"  = VERSION
    "org.opencontainers.image.revision" = REVISION
  }
}

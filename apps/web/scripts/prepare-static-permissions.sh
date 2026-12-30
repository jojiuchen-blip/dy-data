#!/bin/sh
set -eu

# Vite can preserve restrictive source modes when copying public/ into dist/.
# Only the static output is served by the unprivileged nginx worker.
find dist -type d -exec chmod 0755 {} +
find dist -type f -exec chmod 0644 {} +

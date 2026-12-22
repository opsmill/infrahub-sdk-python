Fixed `infrahubctl object create --file` crashing with `_data hasn't been initialized yet` for every file, and made it exit with a readable error when the file is invalid instead of a traceback.

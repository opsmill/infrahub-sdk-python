`Timestamp` now accepts a time with second 60, such as `2016-12-31T23:59:60Z`, and reads it as second 59, where it used to raise `TimestampFormatError`.

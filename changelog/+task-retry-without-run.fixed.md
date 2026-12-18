Fixed `client.task.retry()` raising `TypeError` when the server accepted a retry without returning a task, so both clients now return `None` in that case.

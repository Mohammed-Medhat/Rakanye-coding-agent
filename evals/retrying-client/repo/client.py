def retry_request(operation, attempts=3, sleep=None):
    return operation()

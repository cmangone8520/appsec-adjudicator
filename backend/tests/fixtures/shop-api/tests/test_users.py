TEST_PASSWORD = "hunter2-not-a-real-password"


def test_login(client):
    assert client.login("alice", TEST_PASSWORD)

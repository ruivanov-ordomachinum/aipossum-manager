package runtime

import "testing"

func TestDockerHint(t *testing.T) {
	if dockerHint("docker", "permission denied while trying to connect to the docker API at unix:///var/run/docker.sock") == "" {
		t.Fatal("нет подсказки для docker.sock")
	}
	if dockerHint("docker", "manifest unknown") != "" || dockerHint("ls", "permission denied docker.sock") != "" {
		t.Fatal("лишняя подсказка")
	}
}

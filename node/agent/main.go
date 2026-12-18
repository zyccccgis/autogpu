// AutoGPU node. Only local, installed helpers are executable. No shell or remote code.
package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"time"
)

type config struct{ Server, Secret string }
type job struct {
	Retry bool            `json:"retry"`
	ID    string          `json:"id"`
	Task  json.RawMessage `json:"task"`
}

var hexID = regexp.MustCompile(`^[0-9a-f]{64}$`)
var rejected = errors.New("节点凭证无效或已吊销")
var client = &http.Client{
	Transport:     &http.Transport{TLSHandshakeTimeout: 10 * time.Second, ResponseHeaderTimeout: 35 * time.Second, MaxResponseHeaderBytes: 16384},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

func (c config) post(path, token string, body map[string]any) (job, error) {
	var j job
	data, err := json.Marshal(body)
	if err != nil {
		return j, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, "POST", c.Server+"/agent/"+path, bytes.NewReader(data))
	if err != nil {
		return j, err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")
	res, err := client.Do(req)
	if err != nil {
		return j, err
	}
	defer res.Body.Close()
	if res.StatusCode == 403 {
		return j, rejected
	}
	if res.StatusCode != 200 {
		return j, fmt.Errorf("%s HTTP %d", path, res.StatusCode)
	}
	err = json.NewDecoder(io.LimitReader(res.Body, 8192)).Decode(&j)
	return j, err
}

func collect(task json.RawMessage) map[string]any {
	ctx, cancel := context.WithTimeout(context.Background(), 48*time.Second)
	defer cancel()
	var action struct {
		Action   string
		Internal bool
	}
	if json.Unmarshal(task, &action) != nil || (action.Action == "create" && !action.Internal) {
		return map[string]any{"error": "Agent 禁止宿主机端口映射"}
	}
	cmd := exec.CommandContext(ctx, "/usr/bin/python3", "-Es", "node.py", "127.0.0.1")
	cmd.Stdin = bytes.NewReader(task)
	out, err := cmd.Output()
	var data map[string]any
	if err != nil || json.Unmarshal(out, &data) != nil || data == nil {
		return map[string]any{"error": "本地节点检查或操作失败"}
	}
	if msg, ok := data["error"]; ok {
		return map[string]any{"error": msg}
	}
	return map[string]any{"data": data}
}

var inspect = json.RawMessage(`{"action":"inspect"}`)

func register(server string) error {
	u, err := url.Parse(server)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil || server != "https://"+u.Host {
		return errors.New("需要 HTTPS 地址")
	}
	input, err := io.ReadAll(io.LimitReader(os.Stdin, 128))
	token := strings.TrimSpace(string(input))
	if err != nil || !hexID.MatchString(token) {
		return errors.New("注册令牌格式无效")
	}
	data := collect(inspect)
	if data["error"] != nil {
		return fmt.Errorf("硬件检查失败: %v", data["error"])
	}
	buf := make([]byte, 32)
	if _, err := rand.Read(buf); err != nil {
		return err
	}
	c := config{server, hex.EncodeToString(buf)}
	data["secret"] = c.Secret
	f, err := os.OpenFile("/var/lib/autogpu-agent/config.json", os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	err = json.NewEncoder(f).Encode(c)
	if e := f.Close(); err == nil {
		err = e
	}
	if err != nil {
		return err
	}
	_, err = c.post("enroll", token, data)
	if err == rejected {
		os.Remove(f.Name())
	}
	return err
}

func (c config) run() error {
	go c.sessions()
	for {
		j, err := c.post("poll", c.Secret, collect(inspect))
		if j.Retry {
			time.Sleep(10 * time.Second)
			continue
		}
		if err == nil && j.ID != "" {
			result := collect(j.Task)
			result["id"] = j.ID
			_, err = c.post("result", c.Secret, result)
		}
		if err == rejected {
			return err
		}
		if err != nil {
			log.Print(err)
			time.Sleep(5 * time.Second)
		}
	}
}

func (c config) sessions() {
	key := fmt.Sprintf("%x", sha256.Sum256([]byte("ssh:"+c.Secret)))
	slots := make(chan struct{}, 32)
	for {
		req, err := http.NewRequest("GET", c.Server+"/agent/ssh", nil)
		if err != nil {
			return
		}
		req.Header.Set("Authorization", "Bearer "+key)
		req.Header.Set("Connection", "Upgrade")
		req.Header.Set("Upgrade", "autogpu-ssh")
		res, err := client.Do(req)
		if err != nil {
			time.Sleep(3 * time.Second)
			continue
		}
		conn, ok := res.Body.(io.ReadWriteCloser)
		id := res.Header.Get("X-Container")
		if !ok || res.StatusCode != 101 || res.Header.Get("Upgrade") != "autogpu-ssh" || !hexID.MatchString(id) {
			res.Body.Close()
			time.Sleep(2 * time.Second)
			continue
		}
		select {
		case slots <- struct{}{}:
			go func() { defer func() { <-slots }(); bridge(conn, id) }()
		default:
			conn.Close()
		}
	}
}

func bridge(conn io.ReadWriteCloser, id string) {
	defer conn.Close()
	cmd := exec.Command("/usr/bin/python3", "-Is", "bridge.py")
	cmd.Env = append(os.Environ(), "SSH_ORIGINAL_COMMAND=connect "+id)
	input, err := cmd.StdinPipe()
	if err != nil {
		return
	}
	defer input.Close()
	output, err := cmd.StdoutPipe()
	if err != nil {
		return
	}
	if cmd.Start() != nil {
		return
	}
	done := make(chan struct{}, 2)
	go func() { io.Copy(input, conn); done <- struct{}{} }()
	go func() { io.Copy(conn, output); done <- struct{}{} }()
	<-done
	conn.Close()
	input.Close()
	cmd.Process.Kill()
	cmd.Wait()
	<-done
}

func main() {
	if len(os.Args) == 3 && os.Args[1] == "register" {
		if err := register(os.Args[2]); err != nil {
			log.Fatal(err)
		}
		return
	}
	raw, err := os.ReadFile("/var/lib/autogpu-agent/config.json")
	if err != nil {
		log.Fatal(err)
	}
	var c config
	if json.Unmarshal(raw, &c) != nil || !hexID.MatchString(c.Secret) || !strings.HasPrefix(c.Server, "https://") {
		log.Fatal("配置无效")
	}
	if err = c.run(); err != nil {
		log.Print(err)
		os.Exit(77)
	}
}

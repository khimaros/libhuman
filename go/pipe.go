package libhuman

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"strings"
)

// piped reaches the core in a human-serve helper, for programs built without cgo.
type piped struct {
	command *exec.Cmd
	input   io.WriteCloser
	output  *bufio.Reader
}

func (p *piped) send(request string) (string, error) {
	if _, err := io.WriteString(p.input, request+"\n"); err != nil {
		return "", err
	}
	line, err := p.output.ReadString('\n')
	if err != nil {
		return "", fmt.Errorf("libhuman: the helper stopped: %w", err)
	}
	return strings.TrimSuffix(line, "\n"), nil
}

func (p *piped) close() {
	p.input.Close()
	p.command.Wait()
}

// Start runs a human-serve binary and loads a model file in it. the output for a seed is the same
// as from Load, because it is the same core.
func Start(binary, path string, seed uint64) (*Model, error) {
	command := exec.Command(binary, path, fmt.Sprint(seed))
	input, err := command.StdinPipe()
	if err != nil {
		return nil, err
	}
	output, err := command.StdoutPipe()
	if err != nil {
		return nil, err
	}
	if err := command.Start(); err != nil {
		return nil, err
	}
	model := &Model{link: &piped{command: command, input: input, output: bufio.NewReader(output)}}
	// this must not sample anything, or the output for a seed would differ from Load
	var nothing any
	if err := model.call(map[string]any{"method": "ping"}, &nothing); err != nil {
		model.Close()
		return nil, errors.New("libhuman: could not load " + path)
	}
	return model, nil
}

//go:build !cgo

package libhuman

import "errors"

// Load needs cgo. a program built without it uses Start, which runs the same core in a helper.
func Load(path string, seed uint64) (*Model, error) {
	return nil, errors.New("libhuman: Load needs cgo, use Start with human-serve")
}

//go:build cgo

package libhuman

/*
#cgo CFLAGS: -I${SRCDIR}/../core
#cgo LDFLAGS: ${SRCDIR}/../target/release/libhuman.a -ldl -lm -lpthread
#include <stdlib.h>
#include "libhuman.h"
*/
import "C"

import (
	"errors"
	"runtime"
	"unsafe"
)

// linked reaches the core inside this process.
type linked struct {
	handle *C.Model
}

func (l *linked) send(request string) (string, error) {
	text := C.CString(request)
	defer C.free(unsafe.Pointer(text))
	reply := C.libhuman_call(l.handle, text)
	defer C.libhuman_string_free(reply)
	runtime.KeepAlive(l)
	return C.GoString(reply), nil
}

func (l *linked) close() {
	if l.handle != nil {
		C.libhuman_free(l.handle)
		l.handle = nil
	}
}

// Load reads an exported model file into this process. it needs cgo, and `make core` first.
func Load(path string, seed uint64) (*Model, error) {
	name := C.CString(path)
	defer C.free(unsafe.Pointer(name))
	handle := C.libhuman_load(name, C.uint64_t(seed))
	if handle == nil {
		return nil, errors.New("libhuman: could not load " + path)
	}
	return &Model{link: &linked{handle: handle}}, nil
}

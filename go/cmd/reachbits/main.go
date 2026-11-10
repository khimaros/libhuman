// reachbits prints a reach with each value as the hex of its bits, the same format as the rust
// probe, so the end-to-end tests can compare the two exactly.
package main

import (
	"fmt"
	"math"
	"os"
	"strconv"

	"github.com/khimaros/libhuman/go"
)

const numbers = 6

func main() {
	if len(os.Args) != numbers+3 {
		fmt.Fprintln(os.Stderr, "usage: reachbits <model.json> <seed> <x0> <y0> <x1> <y1> <width> <height>")
		os.Exit(2)
	}
	seed, err := strconv.ParseUint(os.Args[2], 10, 64)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	values := make([]float64, numbers)
	for index := range values {
		if values[index], err = strconv.ParseFloat(os.Args[index+3], 64); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		}
	}
	var model *libhuman.Model
	if helper := os.Getenv("LIBHUMAN_TEST_SERVE"); helper != "" {
		model, err = libhuman.Start(helper, os.Args[1], seed)
	} else {
		model, err = libhuman.Load(os.Args[1], seed)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer model.Close()
	points, err := model.Reach(values[0], values[1], values[2], values[3], values[4], values[5])
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	for _, point := range points {
		for _, value := range []float64{point.WaitMs, point.X, point.Y} {
			fmt.Printf("%016x\n", math.Float64bits(value))
		}
	}
}

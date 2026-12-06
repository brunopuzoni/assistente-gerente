// Package clock dá ao código um relógio que os testes podem fixar.
package clock

import "time"

// Clock informa o instante atual.
type Clock interface {
	Now() time.Time
}

// System é o relógio real.
type System struct{}

// Now devolve time.Now().
func (System) Now() time.Time { return time.Now() }

// Fixed é um relógio parado num instante, para testes.
type Fixed struct {
	T time.Time
}

// Now devolve sempre o mesmo instante.
func (f Fixed) Now() time.Time { return f.T }

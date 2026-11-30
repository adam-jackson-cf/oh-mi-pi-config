package shop

import "errors"

func Charge() error {
	panic("not implemented")
}

func Refund() error {
	return errors.New("refunds are closed")
}

func Guard(ok bool) {
	if !ok {
		panic("invariant broken")
	}
}

var Later = func() {
	panic("TODO")
}

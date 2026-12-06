package domain

import "testing"

func TestStatusLabel(t *testing.T) {
	tests := []struct {
		status PaymentStatus
		want   string
	}{
		{PaymentHeld, "Em análise"},
		{PaymentReleased, "Concluída"},
		{PaymentCancelled, "Cancelada"},
		{PaymentReturned, "Devolvida"},
	}
	for _, tt := range tests {
		t.Run(string(tt.status), func(t *testing.T) {
			if got := StatusLabel(tt.status); got != tt.want {
				t.Errorf("StatusLabel(%q) = %q, quero %q", tt.status, got, tt.want)
			}
		})
	}
}

// Todo estado da lista do contrato precisa de uma redação própria para a
// cliente, e não da redação genérica.
func TestEveryStatusHasALabel(t *testing.T) {
	generic := StatusLabel("desconhecido")
	for _, s := range PaymentStatuses {
		if StatusLabel(s) == generic {
			t.Errorf("estado %q sem redação para a cliente", s)
		}
	}
}

func TestHoldReasonNeverDetailsTheAlerts(t *testing.T) {
	tests := []struct {
		name      string
		hasAlerts bool
		want      string
	}{
		{"com alertas no destino", true, "Alertas registrados na conta de destino"},
		{"sem alertas", false, "Análise de segurança de rotina"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := HoldReason(tt.hasAlerts); got != tt.want {
				t.Errorf("HoldReason(%v) = %q, quero %q", tt.hasAlerts, got, tt.want)
			}
		})
	}
}

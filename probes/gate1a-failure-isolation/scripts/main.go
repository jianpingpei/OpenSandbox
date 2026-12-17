// Copyright 2026 The OpenSandbox Authors
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package main

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

func monoNow() float64 {
	var ts syscall.Timespec
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&ts)), 0)
	if errno != 0 {
		return 0
	}
	return float64(ts.Sec) + float64(ts.Nsec)/1e9
}

type Event struct {
	UTC        string  `json:"utc"`
	Mono       float64 `json:"mono"`
	Method     string  `json:"method"`
	Path       string  `json:"path"`
	SandboxID  string  `json:"sandbox_id"`
	Action     string  `json:"action"`
	Status     int     `json:"status"`
	DurationMs int64   `json:"duration_ms"`
}

type ModeReq struct {
	Mode       string   `json:"mode"`
	ExcludeIDs []string `json:"exclude_ids"`
	FailStatus int      `json:"fail_status"`
	TargetPath string   `json:"target_path"`
	MaxHoldMs  int      `json:"max_hold_ms"`
}

type StateResp struct {
	Mode            string         `json:"mode"`
	HeldSandboxID   string         `json:"held_sandbox_id"`
	HoldArrivedUTC  string         `json:"hold_arrived_utc"`
	HoldArrivedMono float64        `json:"hold_arrived_mono"`
	InitHitsByID    map[string]int `json:"init_hits_by_id"`
	NonInitHitsByID map[string]int `json:"non_init_hits_by_id"`
	TargetHitsByID  map[string]int `json:"target_hits_by_id"`
	RecentEvents    []Event        `json:"recent_events"`
}

type Controller struct {
	mu              sync.Mutex
	mode            string
	excludeIDs      map[string]bool
	failStatus      int
	targetPath      string
	maxHoldMs       int
	heldSandboxID   string
	holdArrivedUTC  string
	holdArrivedMono float64
	holdCh          chan struct{}
	initHits        map[string]int
	nonInitHits     map[string]int
	targetHits      map[string]int
	events          []Event
}

func newController() *Controller {
	return &Controller{
		mode:        "passthrough",
		excludeIDs:  make(map[string]bool),
		failStatus:  500,
		targetPath:  "/init",
		maxHoldMs:   11000,
		initHits:    make(map[string]int),
		nonInitHits: make(map[string]int),
		targetHits:  make(map[string]int),
	}
}

func decodeSandboxID(h http.Header) string {
	scope := h.Get("OpenSandbox-Ingress-To")
	if scope == "" {
		return ""
	}
	parts := strings.Split(scope, ".")
	if len(parts) < 4 || parts[0] != "f1" {
		return ""
	}
	raw, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil {
		return ""
	}
	return string(raw)
}

func (c *Controller) record(ev Event) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.events = append(c.events, ev)
	if len(c.events) > 500 {
		c.events = c.events[len(c.events)-500:]
	}
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (s *statusRecorder) WriteHeader(code int) {
	s.status = code
	s.ResponseWriter.WriteHeader(code)
}

func (s *statusRecorder) Flush() {
	if f, ok := s.ResponseWriter.(http.Flusher); ok {
		f.Flush()
	}
}

func main() {
	dataListen := os.Getenv("INITPROXY_DATA_LISTEN")
	if dataListen == "" {
		dataListen = "127.0.0.1:18661"
	}
	ctrlListen := os.Getenv("INITPROXY_CTRL_LISTEN")
	if ctrlListen == "" {
		ctrlListen = "127.0.0.1:18664"
	}
	upstreamStr := os.Getenv("INITPROXY_UPSTREAM")
	if upstreamStr == "" {
		log.Fatal("Set INITPROXY_UPSTREAM to the test ingress URL")
	}
	upstream, err := url.Parse(upstreamStr)
	if err != nil {
		log.Fatal(err)
	}

	ctrl := newController()
	tr := http.DefaultTransport.(*http.Transport).Clone()
	tr.DisableKeepAlives = true
	tr.Proxy = nil

	proxy := &httputil.ReverseProxy{
		Transport:     tr,
		FlushInterval: -1,
		ErrorLog:      log.New(io.Discard, "", 0),
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(upstream)
			pr.Out.Host = pr.In.Host
		},
	}

	dataHandler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		sbxID := decodeSandboxID(r.Header)
		path := r.URL.Path

		ctrl.mu.Lock()
		if path == "/init" {
			ctrl.initHits[sbxID]++
		} else {
			ctrl.nonInitHits[sbxID]++
		}
		target := ctrl.targetPath
		if target == "" {
			target = "/init"
		}
		if path == target {
			ctrl.targetHits[sbxID]++
		}
		mode := ctrl.mode
		excluded := ctrl.excludeIDs[sbxID]
		failStatus := ctrl.failStatus
		maxHold := ctrl.maxHoldMs
		var waitCh chan struct{}
		action := "passthrough"

		if !excluded && sbxID != "" && path == target {
			if mode == "hold_next_init" {
				action = "held"
				ctrl.heldSandboxID = sbxID
				ctrl.holdArrivedUTC = time.Now().UTC().Format(time.RFC3339Nano)
				ctrl.holdArrivedMono = monoNow()
				if ctrl.holdCh == nil {
					ctrl.holdCh = make(chan struct{})
				}
				waitCh = ctrl.holdCh
				ctrl.mode = "passthrough"
			} else if mode == "fail_next_init" {
				action = fmt.Sprintf("injected_%d", failStatus)
				ctrl.mode = "passthrough"
				ctrl.mu.Unlock()
				w.Header().Set("Content-Type", "application/json")
				w.WriteHeader(failStatus)
				_, _ = fmt.Fprintf(w, `{"code":%d,"message":"injected failure"}`, failStatus)
				ctrl.record(Event{
					UTC: time.Now().UTC().Format(time.RFC3339Nano), Mono: monoNow(),
					Method: r.Method, Path: path, SandboxID: sbxID, Action: action,
					Status: failStatus, DurationMs: time.Since(start).Milliseconds(),
				})
				return
			}
		}
		ctrl.mu.Unlock()

		if waitCh != nil {
			timer := time.NewTimer(time.Duration(maxHold) * time.Millisecond)
			select {
			case <-waitCh:
				action = "released"
			case <-timer.C:
				action = "hold_timeout"
			case <-r.Context().Done():
				action = "client_canceled"
			}
			timer.Stop()
		}

		rec := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
		proxy.ServeHTTP(rec, r)
		ctrl.record(Event{
			UTC: time.Now().UTC().Format(time.RFC3339Nano), Mono: monoNow(),
			Method: r.Method, Path: path, SandboxID: sbxID, Action: action,
			Status: rec.status, DurationMs: time.Since(start).Milliseconds(),
		})
	})

	ctrlMux := http.NewServeMux()
	ctrlMux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(200)
		_, _ = w.Write([]byte("ok\n"))
	})
	ctrlMux.HandleFunc("POST /mode", func(w http.ResponseWriter, r *http.Request) {
		var req ModeReq
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, err.Error(), 400)
			return
		}
		ctrl.mu.Lock()
		ctrl.mode = req.Mode
		ctrl.excludeIDs = make(map[string]bool)
		for _, id := range req.ExcludeIDs {
			ctrl.excludeIDs[id] = true
		}
		if req.FailStatus > 0 {
			ctrl.failStatus = req.FailStatus
		} else {
			ctrl.failStatus = 500
		}
		if req.TargetPath != "" {
			ctrl.targetPath = req.TargetPath
		} else {
			ctrl.targetPath = "/init"
		}
		if req.MaxHoldMs > 0 {
			ctrl.maxHoldMs = req.MaxHoldMs
		} else {
			ctrl.maxHoldMs = 11000
		}
		ctrl.heldSandboxID = ""
		ctrl.holdArrivedUTC = ""
		ctrl.holdArrivedMono = 0
		ctrl.holdCh = make(chan struct{})
		ctrl.mu.Unlock()
		w.WriteHeader(200)
		_, _ = w.Write([]byte(`{"ok":true}`))
	})
	ctrlMux.HandleFunc("POST /release", func(w http.ResponseWriter, _ *http.Request) {
		ctrl.mu.Lock()
		if ctrl.holdCh != nil {
			select {
			case <-ctrl.holdCh:
			default:
				close(ctrl.holdCh)
			}
		}
		ctrl.mu.Unlock()
		w.WriteHeader(200)
		_, _ = w.Write([]byte(`{"released":true}`))
	})
	ctrlMux.HandleFunc("POST /reset_stats", func(w http.ResponseWriter, _ *http.Request) {
		ctrl.mu.Lock()
		ctrl.initHits = make(map[string]int)
		ctrl.nonInitHits = make(map[string]int)
		ctrl.targetHits = make(map[string]int)
		ctrl.events = nil
		ctrl.heldSandboxID = ""
		ctrl.holdArrivedUTC = ""
		ctrl.holdArrivedMono = 0
		ctrl.mu.Unlock()
		w.WriteHeader(200)
		_, _ = w.Write([]byte(`{"reset":true}`))
	})
	ctrlMux.HandleFunc("GET /state", func(w http.ResponseWriter, _ *http.Request) {
		ctrl.mu.Lock()
		resp := StateResp{
			Mode:            ctrl.mode,
			HeldSandboxID:   ctrl.heldSandboxID,
			HoldArrivedUTC:  ctrl.holdArrivedUTC,
			HoldArrivedMono: ctrl.holdArrivedMono,
			InitHitsByID:    make(map[string]int, len(ctrl.initHits)),
			NonInitHitsByID: make(map[string]int, len(ctrl.nonInitHits)),
			TargetHitsByID:  make(map[string]int, len(ctrl.targetHits)),
			RecentEvents:    append([]Event(nil), ctrl.events...),
		}
		for k, v := range ctrl.initHits {
			resp.InitHitsByID[k] = v
		}
		for k, v := range ctrl.nonInitHits {
			resp.NonInitHitsByID[k] = v
		}
		for k, v := range ctrl.targetHits {
			resp.TargetHitsByID[k] = v
		}
		ctrl.mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(resp)
	})

	go func() {
		log.Fatal(http.ListenAndServe(ctrlListen, ctrlMux))
	}()
	log.Printf("initproxy listening data=%s ctrl=%s upstream=%s", dataListen, ctrlListen, upstreamStr)
	log.Fatal(http.ListenAndServe(dataListen, dataHandler))
}

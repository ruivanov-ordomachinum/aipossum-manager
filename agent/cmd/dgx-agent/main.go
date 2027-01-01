// dgx-agent — агент узла DGX Spark Manager (ADR-001).
//
//	dgx-agent join --cp http://<cp>:8080 --code <pairing_code>
//	dgx-agent run
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/signal"
	"syscall"

	"github.com/dgx-kit/agent/internal/channel"
	"github.com/dgx-kit/agent/internal/netcfg"
	"github.com/dgx-kit/agent/internal/pair"
	"github.com/dgx-kit/agent/internal/policy"
	"github.com/dgx-kit/agent/internal/runtime"
	"github.com/dgx-kit/agent/internal/selfupdate"
	"github.com/dgx-kit/agent/internal/state"
	"github.com/dgx-kit/agent/internal/telemetry"
	pb "github.com/dgx-kit/agent/proto/dgxv1"
)

var version = "0.1.0-dev" // -ldflags "-X main.version=..."

func usage() {
	fmt.Fprintln(os.Stderr, "usage: dgx-agent {join|run|version|update-guard} [flags]")
	os.Exit(2)
}

// ExitRejected — код выхода, когда CP отклонил узел (systemd не перезапускает: RestartPreventExitStatus=3).
const ExitRejected = 3

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, nil))
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	fs := flag.NewFlagSet(os.Args[1], flag.ExitOnError)
	dir := fs.String("state-dir", "/etc/dgx/agent", "folder with the key, leaf and CA (0700)")
	switch os.Args[1] {
	case "join":
		cp := fs.String("cp", "", "manager URL, http://<manager>:8080 or https://<manager>:8443")
		code := fs.String("code", "", "code from the Nodes page (one-time, valid for 15 minutes)")
		grpcAddr := fs.String("grpc", "", "manager gRPC address (default <host>:18443)")
		cacert := fs.String("cacert", "", "manager HTTPS certificate for the first contact")
		fs.Bool("insecure-bootstrap", true, "changes nothing: kept for earlier commands, the code proves the manager")
		force := fs.Bool("force", false, "overwrite the existing identity of this node")
		_ = fs.Parse(os.Args[2:])
		if *cp == "" || *code == "" {
			fs.Usage()
			os.Exit(2)
		}
		st := state.Store{Dir: *dir}
		if st.Exists() && !*force {
			log.Error("this node is already joined; to join again use --force", "state_dir", *dir)
			os.Exit(1)
		}
		cfg, err := pair.Join(ctx, pair.Options{CPURL: *cp, GRPCAddr: *grpcAddr, Code: *code, CACertFile: *cacert, Store: st})
		if err != nil {
			log.Error("join failed", "err", err)
			os.Exit(1)
		}
		log.Info("node joined", "node_id", cfg.NodeID, "cp_grpc", cfg.CPGRPC)
	case "run":
		_ = fs.Parse(os.Args[2:])
		st := state.Store{Dir: *dir}
		cfg, err := st.LoadConfig()
		if err != nil {
			log.Error("no node configuration (run dgx-agent join)", "err", err)
			os.Exit(1)
		}
		runtime.Scope = os.Getenv("DGX_AGENT_SCOPE")
		if b := os.Getenv("DGX_AGENT_BIND"); b != "" {
			runtime.BindHost = b // второй узел: движки слушают адрес, по которому CP видит агента
		}
		rules := policy.New(*dir)
		rt := runtime.New()
		rt.Policy = rules
		rt.ImageBase = cfg.CPAPI // образы source=build, которых нет на узле, — копией с CP
		if ca, err := st.LoadCA(); err == nil {
			rt.ImageCA = ca
		}
		tel := telemetry.Default(os.ReadFile)
		tel.ManagedBytes = rt.ManagedBytes
		a := &channel.Agent{Store: st, Config: cfg, Version: version, Telemetry: tel, Runtime: rt, Log: log,
			Net: netcfg.New(netcfg.TmpDirIn(*dir), cfg.CPGRPC)}
		upd := selfupdate.New(*dir, version)
		upd.Allowed = rules.AgentUpdate
		a.OnClient = func(c pb.NodeChannelClient) {
			upd.Fetch = func(ctx context.Context, sum string, w io.Writer) error { return channel.FetchAgent(ctx, c, sum, w) }
		}
		a.Update = upd
		if err := a.Run(ctx); err != nil {
			log.Error("agent stopped", "err", err)
			if errors.Is(err, channel.ErrRejected) {
				os.Exit(ExitRejected) // юнит: RestartPreventExitStatus — отозванный узел не долбит CP рестартами
			}
			os.Exit(1)
		}
	case "update-guard": // запускает сам агент при обновлении (internal/selfupdate), не человек
		_ = fs.Parse(os.Args[2:])
		if err := selfupdate.Guard(*dir, func(f string, v ...any) { log.Info(fmt.Sprintf(f, v...)) }); err != nil {
			log.Error("agent update", "err", err)
			os.Exit(1)
		}
	case "version":
		fmt.Println(version)
	default:
		usage()
	}
}

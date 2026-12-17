// Research Log hub: the always-on relay for the Shared tile (to-dos, notes, documents).
//
// It speaks the same three addresses as the Python hub mode, so dashboards need no change:
//
//	POST /api/shared/sync        merge the caller's shared rows, return all rows + stored file ids
//	PUT  /api/shared/file/{uid}  store a shared document
//	GET  /api/shared/file/{uid}  hand a shared document out
//
// Every request needs the shared key in the X-Hub-Token header. Anything else is refused.
// Rows live in memory and are written to items.json after each change; documents are files.
// Standard library only, so it builds to one small executable:
//
//	go build -o researchlog-hub .
//	PHD_HUB_TOKEN=<key> ./researchlog-hub -addr :5051 -data ./hubdata
package main

import (
	"crypto/subtle"
	"encoding/json"
	"errors"
	"flag"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	maxSyncBody = 8 << 20  // 8 MB of rows per sync
	maxDoc      = 50 << 20 // 50 MB per document
)

// flexInt accepts 0/1, true/false or "1" from clients and always writes 0/1.
type flexInt int

func (f *flexInt) UnmarshalJSON(b []byte) error {
	s := strings.Trim(string(b), `"`)
	switch s {
	case "1", "true":
		*f = 1
	default:
		*f = 0
	}
	return nil
}

// Item is one shared row. Field names match the dashboard's shared_items table.
type Item struct {
	UID       string  `json:"uid"`
	Kind      string  `json:"kind"`
	Title     string  `json:"title"`
	Body      string  `json:"body"`
	Done      flexInt `json:"done"`
	Author    string  `json:"author"`
	EditedBy  string  `json:"edited_by"`
	CreatedAt string  `json:"created_at"`
	UpdatedAt string  `json:"updated_at"`
	Deleted   flexInt `json:"deleted"`
}

var uidRe = regexp.MustCompile(`^[0-9a-f-]{8,40}$`)

func clip(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n]
}

// clean validates a row from a client and trims it to the same limits the dashboard uses.
func clean(it Item) (Item, bool) {
	if !uidRe.MatchString(it.UID) || it.UpdatedAt == "" {
		return it, false
	}
	if it.Kind != "todo" && it.Kind != "note" && it.Kind != "doc" {
		return it, false
	}
	it.Title = clip(it.Title, 500)
	it.Body = clip(it.Body, 200000)
	it.Author = clip(it.Author, 60)
	it.EditedBy = clip(it.EditedBy, 60)
	it.UpdatedAt = clip(it.UpdatedAt, 30)
	if it.CreatedAt == "" {
		it.CreatedAt = it.UpdatedAt
	}
	it.CreatedAt = clip(it.CreatedAt, 30)
	return it, true
}

type hub struct {
	token   []byte
	dataDir string
	fileDir string

	mu    sync.RWMutex
	items map[string]Item
	cache []byte // ready-made JSON array of all rows; rebuilt only when something changes
}

func (h *hub) itemsPath() string { return filepath.Join(h.dataDir, "items.json") }

func (h *hub) load() error {
	h.items = map[string]Item{}
	b, err := os.ReadFile(h.itemsPath())
	if errors.Is(err, os.ErrNotExist) {
		return h.rebuild()
	}
	if err != nil {
		return err
	}
	var list []Item
	if err := json.Unmarshal(b, &list); err != nil {
		return err
	}
	for _, it := range list {
		if c, ok := clean(it); ok {
			h.items[c.UID] = c
		}
	}
	return h.rebuild()
}

// rebuild refreshes the cached JSON. Call with the write lock held (or before serving).
func (h *hub) rebuild() error {
	list := make([]Item, 0, len(h.items))
	for _, it := range h.items {
		list = append(list, it)
	}
	sort.Slice(list, func(i, j int) bool { return list[i].CreatedAt < list[j].CreatedAt })
	b, err := json.Marshal(list)
	if err != nil {
		return err
	}
	h.cache = b
	return nil
}

// save writes items.json atomically. Call with the write lock held.
func (h *hub) save() error {
	tmp := h.itemsPath() + ".tmp"
	if err := os.WriteFile(tmp, h.cache, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, h.itemsPath())
}

func (h *hub) docPath(uid string) string { return filepath.Join(h.fileDir, uid+".bin") }

// merge keeps, for every row, whichever copy was edited last. Returns true if anything changed.
func (h *hub) merge(in []Item) (bool, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	changed := false
	for _, raw := range in {
		it, ok := clean(raw)
		if !ok {
			continue
		}
		if cur, exists := h.items[it.UID]; exists && cur.UpdatedAt >= it.UpdatedAt {
			continue
		}
		h.items[it.UID] = it
		changed = true
		if it.Kind == "doc" && it.Deleted == 1 {
			os.Remove(h.docPath(it.UID))
		}
	}
	if !changed {
		return false, nil
	}
	if err := h.rebuild(); err != nil {
		return true, err
	}
	return true, h.save()
}

func (h *hub) fileIDs() []string {
	ids := []string{}
	entries, err := os.ReadDir(h.fileDir)
	if err != nil {
		return ids
	}
	for _, e := range entries {
		if name := e.Name(); strings.HasSuffix(name, ".bin") {
			ids = append(ids, strings.TrimSuffix(name, ".bin"))
		}
	}
	return ids
}

func (h *hub) authed(r *http.Request) bool {
	got := []byte(r.Header.Get("X-Hub-Token"))
	return len(h.token) >= 8 && subtle.ConstantTimeCompare(got, h.token) == 1
}

func (h *hub) handleSync(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Items []Item `json:"items"`
	}
	body := http.MaxBytesReader(w, r.Body, maxSyncBody)
	if err := json.NewDecoder(body).Decode(&req); err != nil && !errors.Is(err, io.EOF) {
		http.Error(w, `{"error":"bad request"}`, http.StatusBadRequest)
		return
	}
	if _, err := h.merge(req.Items); err != nil {
		log.Printf("save failed: %v", err)
		http.Error(w, `{"error":"could not save"}`, http.StatusInternalServerError)
		return
	}
	files, _ := json.Marshal(h.fileIDs())
	h.mu.RLock()
	items := h.cache
	h.mu.RUnlock()
	w.Header().Set("Content-Type", "application/json")
	w.Write([]byte(`{"items":`))
	w.Write(items)
	w.Write([]byte(`,"files":`))
	w.Write(files)
	w.Write([]byte(`}`))
}

func (h *hub) handleFile(w http.ResponseWriter, r *http.Request, uid string) {
	if !uidRe.MatchString(uid) {
		http.NotFound(w, r)
		return
	}
	path := h.docPath(uid)
	if r.Method == http.MethodGet {
		f, err := os.Open(path)
		if err != nil {
			http.NotFound(w, r)
			return
		}
		defer f.Close()
		st, err := f.Stat()
		if err != nil {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/octet-stream")
		http.ServeContent(w, r, "", st.ModTime(), f)
		return
	}
	// PUT: only for a document row we know about and that is not deleted.
	h.mu.RLock()
	it, ok := h.items[uid]
	h.mu.RUnlock()
	if !ok || it.Kind != "doc" || it.Deleted == 1 {
		http.NotFound(w, r)
		return
	}
	if r.ContentLength > maxDoc {
		http.Error(w, `{"error":"too big"}`, http.StatusRequestEntityTooLarge)
		return
	}
	tmp := path + ".part"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		http.Error(w, `{"error":"could not save"}`, http.StatusInternalServerError)
		return
	}
	_, err = io.Copy(f, http.MaxBytesReader(w, r.Body, maxDoc))
	cerr := f.Close()
	if err != nil || cerr != nil {
		os.Remove(tmp)
		http.Error(w, `{"error":"upload failed"}`, http.StatusBadRequest)
		return
	}
	if err := os.Rename(tmp, path); err != nil {
		os.Remove(tmp)
		http.Error(w, `{"error":"could not save"}`, http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Write([]byte(`{"ok":true}`))
}

func (h *hub) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	const filePrefix = "/api/shared/file/"
	isSync := r.URL.Path == "/api/shared/sync" && r.Method == http.MethodPost
	isFile := strings.HasPrefix(r.URL.Path, filePrefix) && (r.Method == http.MethodGet || r.Method == http.MethodPut)
	if !isSync && !isFile {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	if !h.authed(r) {
		http.Error(w, "Unauthorized", http.StatusUnauthorized)
		return
	}
	if isSync {
		h.handleSync(w, r)
		return
	}
	h.handleFile(w, r, strings.TrimPrefix(r.URL.Path, filePrefix))
}

func main() {
	addr := flag.String("addr", ":5051", "address to listen on")
	data := flag.String("data", "hubdata", "folder for shared rows and documents")
	flag.Parse()

	token := os.Getenv("PHD_HUB_TOKEN")
	if len(token) < 8 {
		log.Fatal("Set PHD_HUB_TOKEN to the shared key (8+ characters), the same one entered on both dashboards.")
	}
	h := &hub{token: []byte(token), dataDir: *data, fileDir: filepath.Join(*data, "files")}
	if err := os.MkdirAll(h.fileDir, 0o700); err != nil {
		log.Fatal(err)
	}
	if err := h.load(); err != nil {
		log.Fatalf("could not read %s: %v", h.itemsPath(), err)
	}
	srv := &http.Server{
		Addr:              *addr,
		Handler:           h,
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       90 * time.Second,
	}
	log.Printf("Research Log hub listening on %s, %d shared rows, data in %s", *addr, len(h.items), *data)
	log.Fatal(srv.ListenAndServe())
}

// This per-user setup engine uses only the Windows APIs and Go standard library.
// NSIS supplies the wizard, the separately checked ZIP and a Shell-created link.
package main

import (
	"archive/zip"
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"unsafe"
)

const zipSHA = "b065c951dbd1c3034384f6e6dd515bdd68dc7f8e924a704048f174082b8fc255"
const manifestSHA = "ffa9e828b059bf839bf68294a5b9e3070dbe0ace5c36149ad24095f7577156b9"
const prefix = "MapleVision-Private-Preview/"
const targetName = "MapleVision-Offline-Preview"
const entryName = "打开 Maple Vision.cmd"

var (
	collision       = errors.New("existing or unusable destination")
	shortcutFailure = errors.New("could not publish shortcut")
	kernel          = syscall.NewLazyDLL("kernel32.dll")
	shell           = syscall.NewLazyDLL("shell32.dll")
)

func knownFolder(id uintptr) (string, error) {
	var name [syscall.MAX_PATH]uint16
	r, _, _ := shell.NewProc("SHGetFolderPathW").Call(0, id, 0, 0, uintptr(unsafe.Pointer(&name[0])))
	if r != 0 {
		return "", fmt.Errorf("known folder: %#x", r)
	}
	p := syscall.UTF16ToString(name[:])
	drive := filepath.VolumeName(p)
	if len(drive) != 2 || drive[1] != ':' || !filepath.IsAbs(p) || filepath.Clean(p) != p {
		return "", collision
	}
	ptr, _ := syscall.UTF16PtrFromString(drive + "\\")
	typ, _, _ := kernel.NewProc("GetDriveTypeW").Call(uintptr(unsafe.Pointer(ptr)))
	if typ != 3 {
		return "", collision
	}
	return p, nil
}

// Use wide paths, open the reparse object itself, then interrogate the held
// object. Do not share deletion. A held file also excludes writers.
func open(path string, directory bool, access, creation uint32) (*os.File, error) {
	ptr, err := syscall.UTF16PtrFromString("\\\\?\\" + path)
	if err != nil {
		return nil, err
	}
	flags := uint32(syscall.FILE_FLAG_OPEN_REPARSE_POINT)
	share := uint32(syscall.FILE_SHARE_READ)
	if directory {
		flags |= syscall.FILE_FLAG_BACKUP_SEMANTICS
		share |= syscall.FILE_SHARE_WRITE
	}
	h, err := syscall.CreateFile(ptr, access, share, nil, creation, flags, 0)
	if err != nil {
		return nil, err
	}
	var info syscall.ByHandleFileInformation
	err = syscall.GetFileInformationByHandle(h, &info)
	if err == nil && (info.FileAttributes&syscall.FILE_ATTRIBUTE_REPARSE_POINT != 0 || (info.FileAttributes&syscall.FILE_ATTRIBUTE_DIRECTORY != 0) != directory || (!directory && info.NumberOfLinks != 1)) {
		err = collision
	}
	if err != nil {
		syscall.CloseHandle(h)
		return nil, err
	}
	return os.NewFile(uintptr(h), path), nil
}

type pins []*os.File

func (p *pins) keep(f *os.File, err error) error {
	if err == nil {
		*p = append(*p, f)
	}
	return err
}
func (p *pins) close() {
	for _, f := range slices.Backward(*p) {
		f.Close()
	}
	*p = nil
}
func (p *pins) dirs(path string) error {
	var parts []string
	for item := path; filepath.Dir(item) != item; item = filepath.Dir(item) {
		parts = append(parts, item)
	}
	for _, item := range slices.Backward(parts) {
		if err := p.keep(open(item, true, 0x81, syscall.OPEN_EXISTING)); err != nil {
			return err
		}
	}
	return nil
}

func absent(path string) error {
	_, err := os.Lstat(path)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	return collision
}

func stateFree(local string, p *pins) error {
	path := local
	for _, name := range []string{"MapleVision", "private-carrier-v1"} {
		path = filepath.Join(path, name)
		f, err := open(path, true, 0x81, syscall.OPEN_EXISTING)
		if os.IsNotExist(err) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("%w: %v", collision, err)
		}
		p.keep(f, nil)
	}
	return absent(filepath.Join(path, manifestSHA))
}

func bytesAt(path string, limit int64) ([]byte, error) {
	f, err := open(path, false, syscall.GENERIC_READ, syscall.OPEN_EXISTING)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	meta, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if meta.Size() < 1 || meta.Size() > limit {
		return nil, errors.New("source size outside bound")
	}
	raw, err := io.ReadAll(io.LimitReader(f, meta.Size()+1))
	if err == nil && int64(len(raw)) != meta.Size() {
		err = errors.New("source size changed")
	}
	return raw, err
}

// FileRenameInfo with ReplaceIfExists=false, using the very handle that
// owned the staged object throughout verification; do not reopen by path.
func publish(f *os.File, dest string) error {
	type renameInfo struct {
		flags uint32
		root  syscall.Handle
		size  uint32
		name  uint16
	}
	name, err := syscall.UTF16FromString(dest)
	if err != nil {
		return err
	}
	name = name[:len(name)-1]
	var fields renameInfo
	offset := unsafe.Offsetof(fields.name)
	raw := make([]byte, int(offset)+2*len(name)+int(unsafe.Sizeof(fields)))
	header := (*renameInfo)(unsafe.Pointer(&raw[0]))
	header.size = uint32(len(name) * 2)
	copy(unsafe.Slice((*uint16)(unsafe.Pointer(&raw[offset])), len(name)), name)
	r, _, e := kernel.NewProc("SetFileInformationByHandle").Call(f.Fd(), 3, uintptr(unsafe.Pointer(&raw[0])), uintptr(len(raw)))
	if r == 0 {
		return e
	}
	return nil
}

func matches(f *os.File, expected [32]byte) error {
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return err
	}
	actual := sha256.New()
	if _, err := io.Copy(actual, f); err != nil {
		return err
	}
	if !bytes.Equal(actual.Sum(nil), expected[:]) {
		return errors.New("installed bytes changed")
	}
	return nil
}

// Every component is a new entry under pinned ancestors. Keep each file open
// without write/delete sharing through the final byte and directory pass.
func checkTree(stage string, root *os.File, archive *zip.Reader, create bool, after func() error) error {
	directories := map[string]*os.File{".": root}
	children := map[string]map[string]bool{".": {}}
	var held pins
	defer held.close()
	type sealed struct {
		file   *os.File
		digest [32]byte
	}
	var sealedFiles []sealed
	var ensure func(string) error
	ensure = func(dir string) error {
		if directories[dir] != nil {
			return nil
		}
		parent := filepath.Dir(dir)
		if err := ensure(parent); err != nil {
			return err
		}
		path := filepath.Join(stage, dir)
		if create {
			if err := os.Mkdir(path, 0700); err != nil {
				return err
			}
		}
		f, err := open(path, true, 0x81, syscall.OPEN_EXISTING)
		if err != nil {
			return err
		}
		held.keep(f, nil)
		directories[dir] = f
		children[dir] = map[string]bool{}
		children[parent][filepath.Base(dir)] = true
		return nil
	}
	total := uint64(0)
	for _, member := range archive.File {
		name, ok := strings.CutPrefix(member.Name, prefix)
		if !ok || !fs.ValidPath(name) || member.Method != zip.Deflate || !member.Mode().IsRegular() {
			return errors.New("unexpected approved ZIP member")
		}
		native, err := filepath.Localize(name)
		if err != nil {
			return err
		}
		total += member.UncompressedSize64
		if total > 163985643 || member.UncompressedSize64 > 256<<20 {
			return errors.New("ZIP budget exceeded")
		}
		parent := filepath.Dir(native)
		if err := ensure(parent); err != nil {
			return err
		}
		access, disposition := uint32(syscall.GENERIC_READ), uint32(syscall.OPEN_EXISTING)
		if create {
			access |= syscall.GENERIC_WRITE
			disposition = syscall.CREATE_NEW
		}
		f, err := open(filepath.Join(stage, native), false, access, disposition)
		if err != nil {
			return err
		}
		held.keep(f, nil)
		source, err := member.Open()
		if err != nil {
			return err
		}
		hash := sha256.New()
		var sink io.Writer = hash
		if create {
			sink = io.MultiWriter(f, hash)
		}
		n, err := io.Copy(sink, io.LimitReader(source, int64(member.UncompressedSize64)+1))
		closeErr := source.Close()
		if err != nil {
			return err
		}
		if closeErr != nil {
			return closeErr
		}
		if uint64(n) != member.UncompressedSize64 {
			return io.ErrUnexpectedEOF
		}
		var sum [32]byte
		copy(sum[:], hash.Sum(nil))
		sealedFiles = append(sealedFiles, sealed{f, sum})
		children[parent][filepath.Base(native)] = true
	}
	if len(sealedFiles) != 5582 || total != 163985643 {
		return errors.New("incomplete ZIP manifest")
	}
	for _, row := range sealedFiles {
		if err := matches(row.file, row.digest); err != nil {
			return err
		}
	}
	for dir, f := range directories {
		actual, err := f.ReadDir(-1)
		if err != nil {
			return err
		}
		if len(actual) != len(children[dir]) {
			return errors.New("unexpected installed directory membership")
		}
		for _, item := range actual {
			if !children[dir][item.Name()] {
				return errors.New("unexpected installed member")
			}
		}
	}
	if after != nil {
		return after()
	}
	return nil
}

func install() error {
	local, err := knownFolder(0x1c)
	if err != nil {
		return err
	}
	programs, err := knownFolder(2)
	if err != nil {
		return err
	}
	if !strings.EqualFold(filepath.VolumeName(local), filepath.VolumeName(programs)) {
		return collision
	}
	var parents pins
	defer parents.close()
	if err := parents.dirs(local); err != nil {
		return err
	}
	if err := parents.dirs(programs); err != nil {
		return err
	}
	target := filepath.Join(local, targetName)
	link := filepath.Join(programs, "Maple Vision 离线预览.lnk")
	if err := absent(target); err != nil {
		return err
	}
	if err := absent(link); err != nil {
		return err
	}
	if err := stateFree(local, &parents); err != nil {
		return err
	}
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	raw, err := bytesAt(filepath.Join(filepath.Dir(exe), "carrier.zip"), 101493174)
	if err != nil {
		return err
	}
	sum := sha256.Sum256(raw)
	if hex.EncodeToString(sum[:]) != zipSHA {
		return errors.New("unapproved offline ZIP")
	}
	archive, err := zip.NewReader(bytes.NewReader(raw), int64(len(raw)))
	if err != nil {
		return err
	}
	if len(archive.File) != 5582 {
		return errors.New("incorrect original ZIP member count")
	}
	stage := filepath.Join(local, "MapleVision-install-"+rand.Text())
	if err := os.Mkdir(stage, 0700); err != nil {
		return err
	}
	const deleteAccess = 0x10000
	root, err := open(stage, true, 0x81|deleteAccess, syscall.OPEN_EXISTING)
	if err != nil {
		return err
	}
	defer root.Close()
	if err := checkTree(stage, root, archive, true, nil); err != nil {
		return fmt.Errorf("verify staged files: %w", err)
	}
	if err := stateFree(local, &parents); err != nil {
		return err
	}
	if err := absent(link); err != nil {
		return err
	}
	if err := publish(root, target); err != nil {
		return fmt.Errorf("publish staged carrier: %w", err)
	}
	// Subordinate handles had to close before the Windows directory rename.
	// Recheck the published tree, holding its files until shortcut publication.
	var duplicate syscall.Handle
	process, err := syscall.GetCurrentProcess()
	if err != nil {
		return err
	}
	if err := syscall.DuplicateHandle(process, syscall.Handle(root.Fd()), process, &duplicate, 0, false, syscall.DUPLICATE_SAME_ACCESS); err != nil {
		return err
	}
	fresh := os.NewFile(uintptr(duplicate), target)
	defer fresh.Close()
	return checkTree(target, fresh, archive, false, func() error {
		if err := stateFree(local, &parents); err != nil {
			return err
		}
		shortcut, err := shortcutBytes(filepath.Join(target, entryName), target)
		if err != nil {
			return fmt.Errorf("%w: %v", shortcutFailure, err)
		}
		candidate, err := open(stage+".lnk", false, syscall.GENERIC_READ|syscall.GENERIC_WRITE|deleteAccess, syscall.CREATE_NEW)
		if err != nil {
			return fmt.Errorf("%w: %v", shortcutFailure, err)
		}
		defer candidate.Close()
		if _, err := candidate.Write(shortcut); err != nil {
			return fmt.Errorf("%w: %v", shortcutFailure, err)
		}
		if err := matches(candidate, sha256.Sum256(shortcut)); err != nil {
			return fmt.Errorf("%w: %v", shortcutFailure, err)
		}
		if err := publish(candidate, link); err != nil {
			return fmt.Errorf("%w: %v", shortcutFailure, err)
		}
		return nil
	})
}

func main() {
	if err := install(); err != nil {
		// Exit codes are consumed by the Chinese installer wizard; normal
		// launches do not accidentally expose a shell or require arguments.
		fmt.Fprintln(os.Stderr, err)
		if !errors.Is(err, collision) {
			if diagnostic, e := os.CreateTemp("", "MapleVision-installer-error-*.txt"); e == nil {
				fmt.Fprintln(diagnostic, err)
				diagnostic.Close()
			}
		}
		if errors.Is(err, collision) {
			os.Exit(2)
		}
		if errors.Is(err, shortcutFailure) {
			os.Exit(6)
		}
		os.Exit(3)
	}
}

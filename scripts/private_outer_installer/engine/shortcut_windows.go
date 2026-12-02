package main

import (
	"errors"
	"fmt"
	"runtime"
	"syscall"
	"unsafe"
)

// Shell-created links carry an ID list and file metadata. Construct the link
// only after the target exists, and serialize to memory rather than asking the
// Shell to overwrite any path or original user shortcut.
func shortcutBytes(target, working string) ([]byte, error) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	ole := syscall.NewLazyDLL("ole32.dll")
	hr, _, _ := ole.NewProc("CoInitializeEx").Call(0, 2)
	if err := hresult("CoInitializeEx", hr); err != nil {
		return nil, err
	}
	defer ole.NewProc("CoUninitialize").Call()
	class := syscall.GUID{Data1: 0x00021401, Data4: [8]byte{0xc0, 0, 0, 0, 0, 0, 0, 0x46}}
	shellLinkW := syscall.GUID{Data1: 0x000214f9, Data4: class.Data4}
	persistStream := syscall.GUID{Data1: 0x00000109, Data4: class.Data4}
	var link, persist *comObject
	hr, _, _ = ole.NewProc("CoCreateInstance").Call(uintptr(unsafe.Pointer(&class)), 0, 1,
		uintptr(unsafe.Pointer(&shellLinkW)), uintptr(unsafe.Pointer(&link)))
	if err := hresult("CoCreateInstance(ShellLink)", hr); err != nil {
		return nil, err
	}
	defer link.release()
	targetUTF, err := syscall.UTF16PtrFromString(target)
	if err != nil {
		return nil, err
	}
	workingUTF, err := syscall.UTF16PtrFromString(working)
	if err != nil {
		return nil, err
	}
	// IShellLinkW::SetPath, IShellLinkW::SetWorkingDirectory.
	hr, _, _ = syscall.SyscallN(link.vtable[20], uintptr(unsafe.Pointer(link)), uintptr(unsafe.Pointer(targetUTF)))
	if err := hresult("SetPath", hr); err != nil {
		return nil, err
	}
	hr, _, _ = syscall.SyscallN(link.vtable[9], uintptr(unsafe.Pointer(link)), uintptr(unsafe.Pointer(workingUTF)))
	if err := hresult("SetWorkingDirectory", hr); err != nil {
		return nil, err
	}
	hr, _, _ = syscall.SyscallN(link.vtable[0], uintptr(unsafe.Pointer(link)), uintptr(unsafe.Pointer(&persistStream)), uintptr(unsafe.Pointer(&persist)))
	if err := hresult("QueryInterface(IPersistStream)", hr); err != nil {
		return nil, err
	}
	defer persist.release()

	// An HGLOBAL-backed IStream starts at offset zero and releases the memory
	// when the final reference closes. Copy only the stream's written length.
	var stream *comObject
	hr, _, _ = ole.NewProc("CreateStreamOnHGlobal").Call(0, 1, uintptr(unsafe.Pointer(&stream)))
	if err := hresult("CreateStreamOnHGlobal", hr); err != nil {
		return nil, err
	}
	defer stream.release()
	hr, _, _ = syscall.SyscallN(persist.vtable[6], uintptr(unsafe.Pointer(persist)), uintptr(unsafe.Pointer(stream)), 1)
	if err := hresult("IPersistStream.Save", hr); err != nil {
		return nil, err
	}
	var length uint64
	// IStream::Seek: STREAM_SEEK_END retrieves the logical length, then reset to start.
	hr, _, _ = syscall.SyscallN(stream.vtable[5], uintptr(unsafe.Pointer(stream)), 0, 2, uintptr(unsafe.Pointer(&length)))
	if err := hresult("IStream.Seek(end)", hr); err != nil {
		return nil, err
	}
	if length < 76 || length > 1<<20 {
		return nil, errors.New("invalid serialized shell link length")
	}
	hr, _, _ = syscall.SyscallN(stream.vtable[5], uintptr(unsafe.Pointer(stream)), 0, 0, 0)
	if err := hresult("IStream.Seek(start)", hr); err != nil {
		return nil, err
	}
	result := make([]byte, int(length))
	var read uint32
	hr, _, _ = syscall.SyscallN(stream.vtable[3], uintptr(unsafe.Pointer(stream)), uintptr(unsafe.Pointer(&result[0])), uintptr(length), uintptr(unsafe.Pointer(&read)))
	if err := hresult("IStream.Read", hr); err != nil {
		return nil, err
	}
	if uint64(read) != length {
		return nil, errors.New("incomplete serialized shell link")
	}
	return result, nil
}

type comObject struct{ vtable *[21]uintptr }

func (o *comObject) release() { syscall.SyscallN(o.vtable[2], uintptr(unsafe.Pointer(o))) }
func hresult(operation string, value uintptr) error {
	if int32(value) < 0 {
		return fmt.Errorf("%s: HRESULT %#08x", operation, uint32(value))
	}
	return nil
}

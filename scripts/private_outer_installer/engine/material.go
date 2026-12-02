// The builder embeds the same bytes that authorized its carrier, before NSIS compiles the EXE.
package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
)

const prefix = "MapleVision-Private-Preview/"

//go:embed material-v1.json
var materialBytes []byte

type carrierIdentity struct {
	ZIPHash      string `json:"zip_sha256"`
	ManifestHash string `json:"manifest_sha256"`
	ZIPBytes     int64  `json:"zip_bytes"`
	Members      int    `json:"members"`
	Expanded     uint64 `json:"expanded_bytes"`
}

var approved = func() carrierIdentity {
	var v struct {
		Version int             `json:"schema_version"`
		Carrier carrierIdentity `json:"carrier"`
	}
	if err := json.Unmarshal(materialBytes, &v); err != nil || v.Version != 1 {
		panic("invalid embedded installer material")
	}
	c := v.Carrier
	if !validDigest(c.ZIPHash) || !validDigest(c.ManifestHash) || c.ZIPBytes < 1 || c.ZIPBytes > 256<<20 ||
		c.Members < 1 || c.Members > 18000 || c.Expanded < 1 || c.Expanded > 768<<20 {
		panic("invalid embedded carrier identity")
	}
	return c
}()

func validDigest(s string) bool {
	digest, err := hex.DecodeString(s)
	return err == nil && len(digest) == sha256.Size && hex.EncodeToString(digest) == s
}

func (c carrierIdentity) archive(raw []byte) (*zip.Reader, error) {
	sum := sha256.Sum256(raw)
	if int64(len(raw)) != c.ZIPBytes || hex.EncodeToString(sum[:]) != c.ZIPHash {
		return nil, errors.New("unapproved offline ZIP")
	}
	archive, err := zip.NewReader(bytes.NewReader(raw), int64(len(raw)))
	if err != nil {
		return nil, err
	}
	if len(archive.File) != c.Members {
		return nil, errors.New("incorrect original ZIP member count")
	}
	var total uint64
	manifestFound := false
	for _, member := range archive.File {
		if member.UncompressedSize64 > c.Expanded-total || member.UncompressedSize64 > 256<<20 {
			return nil, errors.New("ZIP budget exceeded")
		}
		total += member.UncompressedSize64
		if member.Name == prefix+"carrier-manifest.json" {
			if manifestFound {
				return nil, errors.New("duplicate carrier manifest")
			}
			stream, err := member.Open()
			if err != nil {
				return nil, err
			}
			hash := sha256.New()
			n, err := io.Copy(hash, io.LimitReader(stream, int64(member.UncompressedSize64)+1))
			closeErr := stream.Close()
			if err != nil {
				return nil, err
			}
			if closeErr != nil {
				return nil, closeErr
			}
			if uint64(n) != member.UncompressedSize64 || hex.EncodeToString(hash.Sum(nil)) != c.ManifestHash {
				return nil, errors.New("unapproved carrier manifest")
			}
			manifestFound = true
		}
	}
	if !manifestFound || total != c.Expanded {
		return nil, errors.New("incorrect expanded carrier contents")
	}
	return archive, nil
}

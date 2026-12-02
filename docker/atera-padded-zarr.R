# Regression for the upstream 6.0.1 Zarr-v2 padded-edge fix; no algorithm patch.
suppressPackageStartupMessages(library(Seurat))
future::plan(future::sequential)
local({
  root <- tempfile("atera-edge-")
  dir.create(root, mode="0700")
  on.exit(unlink(root, recursive=TRUE))
  read.array <- getFromNamespace(".AteraReadArray", "Seurat")
  index.zip <- getFromNamespace(".AteraZipIndex", "Seurat")
  for (order in c("C", "F")) for (shape in list(c(2L,2L), c(3L,4L), c(3L,1L))) {
    id <- paste(order,paste(shape,collapse="x"),sep="-")
    folder <- file.path(root,id)
    dir.create(file.path(folder,"arr"), recursive=TRUE)
    expected <- matrix(seq_len(prod(shape)), nrow=shape[1], ncol=shape[2])
    chunks <- c(2L,3L)
    meta <- list(zarr_format=2L,shape=shape,chunks=chunks,dtype="<f4",order=order,
                 fill_value=0,filters=NULL,
                 compressor=list(id="blosc",cname="lz4",clevel=5L,shuffle=1L,blocksize=0L))
    writeLines(jsonlite::toJSON(meta,auto_unbox=TRUE,null="null"),file.path(folder,"arr/.zarray"))
    for (ri in 0:(ceiling(shape[1]/chunks[1])-1L)) for (ci in 0:(ceiling(shape[2]/chunks[2])-1L)) {
      stored <- matrix(0,nrow=chunks[1],ncol=chunks[2])
      rows <- seq.int(ri*chunks[1]+1L,min(shape[1],(ri+1L)*chunks[1]))
      cols <- seq.int(ci*chunks[2]+1L,min(shape[2],(ci+1L)*chunks[2]))
      stored[seq_along(rows),seq_along(cols)] <- expected[rows,cols,drop=FALSE]
      values <- if (order == "C") as.vector(t(stored)) else as.vector(stored)
      compressed <- blosc::blosc_compress(as.numeric(values),dtype="<f4")
      writeBin(compressed,file.path(folder,"arr",paste(ri,ci,sep=".")))
    }
    archive <- file.path(root,paste0(id,".zip"))
    py <- "import pathlib,sys,zipfile; r=pathlib.Path(sys.argv[1]); z=zipfile.ZipFile(sys.argv[2],'x',compression=zipfile.ZIP_STORED); [z.write(p,p.relative_to(r).as_posix()) for p in r.rglob('*') if p.is_file()]; z.close()"
    stopifnot(system2("python3",c("-c",shQuote(py),shQuote(folder),shQuote(archive))) == 0L)
    zidx <- index.zip(archive)
    con <- file(archive,"rb")
    for (parallel in c(FALSE,TRUE)) {
      actual <- read.array(con,zidx,"arr",parallel=parallel)
      stopifnot(isTRUE(all.equal(actual,expected)))
      actual <- read.array(con,zidx,"arr",row.range=c(2L,shape[1]),parallel=parallel)
      stopifnot(isTRUE(all.equal(actual,expected[2:shape[1],,drop=FALSE])))
    }
    close(con)
    cat("PASS padded Zarr",id,"full/subrange sequential/future\n")
  }
})
cat("ATERA_PADDED_ZARR_PASS\n")
